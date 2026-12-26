"""Read-only campaign document and object-graph lookup for GM tool calls."""
import json
import re

from sakaki_gm.scratch_context import snapshot_revision


_CONTEXT_STOP_WORDS = {
    "a", "about", "after", "all", "also", "an", "and", "answer", "answering",
    "any", "are", "as", "at", "be", "before", "by", "can", "campaign",
    "change", "conditions", "could", "do", "does", "exact", "for", "from",
    "full", "four", "get", "give", "how", "in", "inspect", "is", "it",
    "items", "lookup", "me", "must", "of", "on", "or", "play", "please",
    "search", "separate", "show", "state", "tell", "that", "the", "their",
    "then", "there", "these", "this", "those", "to", "tools", "use", "was",
    "what", "when", "where", "which", "while", "who", "why", "with", "would",
    "you", "benefit", "conditional",
}

LOCATION_INFERENCE = {
    "recorded_presence": (
        "A located_at relationship is evidence of recorded presence at a location."
    ),
    "unlinked_presence": "unknown",
    "absence_of_link_proves_absence": False,
    "encounter_likelihood": "gm_adjudication",
}


CAMPAIGN_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_documents",
            "description": (
                "Search campaign reference documents for lore, rules, history, "
                "and other written facts. Use this when a question depends on "
                "campaign-specific information not already in the current state."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Distinctive names and terms to search for.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 8,
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_objects",
            "description": (
                "Search named campaign objects such as characters, items, "
                "locations, containers, and other graph entities. A character "
                "result includes current hit points and spent uses from the "
                "sheet. An item result includes spent uses recorded against "
                "that item. A missing search result does not establish that "
                "an object or person is absent."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Object names or descriptive terms to search.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 8,
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_object",
            "description": (
                "Get one campaign object's description and its direct incoming "
                "and outgoing graph relationships. A character lookup includes "
                "current hit points and spent uses from the sheet. An item "
                "lookup includes spent uses recorded against that item. Use an "
                "exact object ID from search_objects or current state. Missing "
                "relationships mean unknown, not impossible or absent."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "object_id": {
                        "type": "string",
                        "description": "The exact campaign object ID.",
                    },
                },
                "required": ["object_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_location",
            "description": (
                "Get a location and characters with explicit located_at links "
                "to it. Unlinked presence is unknown, not proof nobody is there; "
                "encounter likelihood remains GM adjudication."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "location_object_id": {
                        "type": "string",
                        "description": "The exact location object ID.",
                    },
                },
                "required": ["location_object_id"],
                "additionalProperties": False,
            },
        },
    },
]


def retrieve_campaign_context(
    db,
    query: str,
    document_limit=4,
    object_limit=8,
    *,
    scratch=None,
) -> dict:
    terms = list(dict.fromkeys(
        term for term in re.findall(r"[\w'-]+", query.casefold())
        if term not in _CONTEXT_STOP_WORDS
    ))
    if not terms:
        raise ValueError("The request does not contain searchable campaign terms.")
    search_query = " ".join(terms[:12])
    documents = search_documents(db, search_query, document_limit)
    objects = search_objects(db, search_query, object_limit)
    if scratch is not None:
        documents = _stage_documents(scratch, documents, db)
        objects = _stage_objects(scratch, objects, db)
        return scratch.export_prompt_pack(include_ids=True) | {
            "location_inference": LOCATION_INFERENCE,
        }
    return {
        "documents": documents,
        "objects": objects,
        "location_inference": LOCATION_INFERENCE,
    }


def execute_campaign_tool(db, name: str, arguments: dict, *, scratch=None) -> dict:
    if not isinstance(arguments, dict):
        raise TypeError("Tool arguments must be a JSON object.")
    if scratch is not None:
        # Tool calls belong to this turn's scratch; reject mismatched IDs early.
        if "context_id" in arguments:
            scratch.require_context_id(arguments.get("context_id"))
        scratch.begin_round()
    if name == "search_documents":
        documents = search_documents(
            db, arguments.get("query"), arguments.get("limit", 5)
        )
        if scratch is not None:
            documents = _stage_documents(scratch, documents, db)
        result = {"documents": documents}
    elif name == "search_objects":
        objects = search_objects(
            db, arguments.get("query"), arguments.get("limit", 5)
        )
        if scratch is not None:
            objects = _stage_objects(scratch, objects, db)
        result = {
            "objects": objects,
            "location_inference": LOCATION_INFERENCE,
        }
    elif name == "inspect_object":
        result = inspect_object(db, arguments.get("object_id"))
        if scratch is not None and "object" in result:
            staged = dict(result["object"])
            staged["properties"] = result.get("properties")
            staged["relationships"] = result.get("relationships")
            record_id = _stage_objects(scratch, [staged], db)[0]["record_id"]
            result = {**result, "record_id": record_id}
    elif name == "inspect_location":
        result = inspect_location(db, arguments.get("location_object_id"))
        if scratch is not None and "location" in result:
            location = dict(result["location"])
            if location.get("object_id"):
                record_id = _stage_objects(scratch, [location], db)[0]["record_id"]
                result = {**result, "record_id": record_id}
    else:
        raise ValueError(f"Unknown campaign lookup tool {name!r}.")
    if scratch is not None:
        result = {
            "context_id": scratch.context_id,
            "rounds_used": scratch.rounds_used,
            **result,
        }
    return result


def _stage_documents(scratch, documents: list[dict], db=None) -> list[dict]:
    staged = []
    for document in documents:
        revision = None
        if db is not None and document.get("id") is not None:
            row = db.execute(
                "SELECT id, title, content FROM notes WHERE id=?",
                (document["id"],),
            ).fetchone()
            if row is not None:
                revision = snapshot_revision({
                    "id": row["id"],
                    "title": row["title"],
                    "content": row["content"] or "",
                })
        record_id = scratch.stage(
            "document",
            str(document["id"]),
            document,
            revision=revision,
        )
        staged.append({**document, "record_id": record_id})
    return staged


def _stage_objects(scratch, objects: list[dict], db=None) -> list[dict]:
    staged = []
    for obj in objects:
        revision = None
        object_id = obj.get("object_id")
        if db is not None and object_id:
            row = db.execute(
                """
                SELECT object_id, name, object_type, geography_kind, description,
                       properties
                FROM objects WHERE object_id=?
                """,
                (object_id,),
            ).fetchone()
            if row is not None:
                revision = snapshot_revision({
                    "object_id": row["object_id"],
                    "name": row["name"],
                    "object_type": row["object_type"],
                    "geography_kind": row["geography_kind"],
                    "description": row["description"] or "",
                    "properties": row["properties"],
                })
        record_id = scratch.stage(
            "object",
            str(object_id),
            obj,
            revision=revision,
        )
        staged.append({**obj, "record_id": record_id})
    return staged


def search_documents(db, query, limit=5) -> list[dict]:
    terms = _query_terms(query)
    limit = _limit(limit)
    results = []
    for row in db.execute("SELECT id, title, content FROM notes"):
        title = row["title"] or ""
        if title.casefold().startswith("[obsolete reference]"):
            continue
        content = row["content"] or ""
        score = _score(terms, f"{title}\n{content}")
        if not score:
            continue
        results.append({
            "id": row["id"],
            "title": title,
            "excerpt": _excerpt(content, terms),
            "_score": score,
        })
    results.sort(key=lambda item: (-item["_score"], item["title"].casefold(), item["id"]))
    return [{key: value for key, value in row.items() if key != "_score"}
            for row in results[:limit]]


def search_objects(db, query, limit=5) -> list[dict]:
    terms = _query_terms(query)
    limit = _limit(limit)
    results = []
    for row in db.execute(
        """
        SELECT object_id, name, object_type, geography_kind, description,
               properties
        FROM objects
        """
    ):
        description = row["description"] or ""
        score = _score(
            terms,
            " ".join((
                row["name"] or "",
                row["object_type"] or "",
                row["geography_kind"] or "",
                description,
            )),
        )
        if not score:
            continue
        results.append({
            "object_id": row["object_id"],
            "name": row["name"],
            "object_type": row["object_type"],
            "geography_kind": row["geography_kind"],
            "description": description[:1200],
            "properties": json.loads(row["properties"]),
            "_score": score,
        })
    results.sort(
        key=lambda item: (
            -item["_score"],
            item["name"].casefold(),
            item["object_id"],
        )
    )
    matched = []
    for row in results[:limit]:
        result = {key: value for key, value in row.items() if key != "_score"}
        if result["object_type"] == "character":
            result["recorded_locations"] = _recorded_locations(
                db, result["object_id"]
            )
            result.update(_character_sheet_state(db, result["object_id"]))
        elif (result["object_type"] or "").casefold() == "item":
            result["spent_uses"] = _spent_uses_for_item(db, result["object_id"])
        elif (
            (result["geography_kind"] or "").casefold()
            not in {"", "unspecified"}
            or (result["object_type"] or "").casefold() in {"location", "room"}
        ):
            result["location_context"] = inspect_location(
                db, result["object_id"]
            )
        matched.append(result)
    return matched


def inspect_object(db, object_id) -> dict:
    if not isinstance(object_id, str) or not object_id.strip():
        raise ValueError("object_id must be a non-empty string.")
    object_id = object_id.strip()
    row = db.execute(
        """
        SELECT object_id, name, object_type, geography_kind, description,
               properties
        FROM objects WHERE object_id=?
        """,
        (object_id,),
    ).fetchone()
    if row is None:
        return {"error": f"No campaign object found for ID {object_id!r}."}
    result = {
        "object": {
            key: row[key]
            for key in (
                "object_id", "name", "object_type", "geography_kind",
                "description",
            )
        },
        "properties": json.loads(row["properties"]),
        "relationships": [],
        "location_inference": LOCATION_INFERENCE,
    }
    if row["object_type"] == "character":
        result.update(_character_sheet_state(db, object_id))
    elif (row["object_type"] or "").casefold() == "item":
        result["spent_uses"] = _spent_uses_for_item(db, object_id)
    for link in db.execute(
        """
        SELECT link.relation, link.from_object_id, source.name AS from_name,
               link.to_object_id, target.name AS to_name, link.properties,
               link.notes
        FROM object_links AS link
        JOIN objects AS source ON source.object_id=link.from_object_id
        JOIN objects AS target ON target.object_id=link.to_object_id
        WHERE link.from_object_id=? OR link.to_object_id=?
        ORDER BY link.id LIMIT 40
        """,
        (object_id, object_id),
    ):
        relationship = dict(link)
        relationship["properties"] = json.loads(relationship["properties"])
        result["relationships"].append(relationship)
    return result


def inspect_location(db, location_object_id) -> dict:
    if not isinstance(location_object_id, str) or not location_object_id.strip():
        raise ValueError("location_object_id must be a non-empty string.")
    location_object_id = location_object_id.strip()
    row = db.execute(
        """
        SELECT object_id, name, object_type, geography_kind, description
        FROM objects WHERE object_id=?
        """,
        (location_object_id,),
    ).fetchone()
    if row is None:
        return {
            "error": f"No campaign object found for ID {location_object_id!r}."
        }
    characters = []
    for link in db.execute(
        """
        SELECT source.object_id, source.name, link.properties, link.notes
        FROM object_links AS link
        JOIN objects AS source ON source.object_id=link.from_object_id
        WHERE link.relation='located_at'
          AND link.to_object_id=?
          AND source.object_type='character'
        ORDER BY source.name COLLATE NOCASE, source.object_id
        """,
        (location_object_id,),
    ):
        presence = dict(link)
        presence["properties"] = json.loads(presence["properties"])
        characters.append(presence)
    return {
        "location": dict(row),
        "presence_status": "recorded" if characters else "unknown",
        "known_presences": characters,
        "unlinked_presence": "unknown",
        "absence_of_link_proves_absence": False,
        "encounter_likelihood": "gm_adjudication",
    }


def _character_sheet_state(db, character_object_id: str) -> dict:
    """Current hit points and spent uses live on the sheet, not the object row."""
    row = db.execute(
        "SELECT data FROM characters WHERE object_id=?",
        (character_object_id,),
    ).fetchone()
    if row is None:
        return {}
    try:
        data = json.loads(row["data"])
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    spent = data.get("spent_uses")
    if not isinstance(spent, list):
        spent = []
    hp_max = data.get("hp_max")
    if hp_max is None:
        hp_max = data.get("max_hp")
    return {
        "hp_current": data.get("hp_current"),
        "hp_max": hp_max,
        "spent_uses": spent,
    }


def _spent_uses_for_item(db, item_object_id: str) -> list[dict]:
    """Spent uses live on character sheets; attach those that name this item."""
    found = []
    for row in db.execute(
        "SELECT object_id, name, data FROM characters ORDER BY id"
    ):
        try:
            data = json.loads(row["data"])
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        spent = data.get("spent_uses")
        if not isinstance(spent, list):
            continue
        for entry in spent:
            if not isinstance(entry, dict):
                continue
            if entry.get("item_object_id") != item_object_id:
                continue
            found.append({
                "character_object_id": row["object_id"],
                "character_name": row["name"],
                **entry,
            })
    return found


def _recorded_locations(db, character_object_id: str) -> list[dict]:
    locations = []
    for link in db.execute(
        """
        SELECT target.object_id, target.name, target.object_type,
               target.geography_kind, link.properties, link.notes
        FROM object_links AS link
        JOIN objects AS target ON target.object_id=link.to_object_id
        WHERE link.relation='located_at'
          AND link.from_object_id=?
        ORDER BY target.name COLLATE NOCASE, target.object_id
        """,
        (character_object_id,),
    ):
        location = dict(link)
        location["properties"] = json.loads(location["properties"])
        locations.append(location)
    return locations


def _query_terms(query) -> list[str]:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Search query must be a non-empty string.")
    terms = list(dict.fromkeys(re.findall(r"[\w'-]+", query.casefold())))
    if not terms:
        raise ValueError("Search query must contain searchable terms.")
    return terms[:24]


def _score(terms: list[str], text: str) -> int:
    tokens = re.findall(r"[\w'-]+", text.casefold())
    return sum(tokens.count(term) for term in terms)


def _excerpt(content: str, terms: list[str]) -> str:
    lines = content.splitlines()
    scored = [
        (sum(term in line.casefold() for term in terms), index, line.strip())
        for index, line in enumerate(lines)
    ]
    matches = [
        line for score, _index, line in sorted(
            (entry for entry in scored if entry[0]),
            key=lambda entry: (-entry[0], entry[1]),
        )[:3]
    ]
    if matches:
        return "\n".join(matches)[:1200]
    return content.strip()[:1200]


def _limit(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("limit must be an integer between 1 and 8.")
    if not 1 <= value <= 8:
        raise ValueError("limit must be an integer between 1 and 8.")
    return value
