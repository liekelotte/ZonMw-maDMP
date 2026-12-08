#!/usr/bin/env python3
"""Structure check for FAIR Wizard knowledge model (.km) files.

Usage: python3 scripts/check_km.py KMs/*.km [--base OLD.km]

Checks that the file keeps the shape FAIR Wizard expects: valid JSON,
metamodel 20, the same keys on every package and event as the existing
entries, a consistent version chain, and events that replay cleanly
(every parent exists, nothing is added twice, edits and deletes point at
existing entities, tags/phases/integrations referenced actually exist).
With --base, also checks that events already in the base file were not
changed (UUIDs, parents, content).
"""
import json, os, sys

TOP_KEYS = {"id", "metamodelVersion", "name", "packages", "version"}
PKG_KEYS = {"createdAt", "description", "events", "forkOfPackageId", "forkOfPackageVersion",
            "id", "language", "license", "mergeCheckpointPackageId",
            "mergeCheckpointPackageVersion", "metamodelVersion", "name", "nonEditable",
            "phase", "previousPackageId", "previousPackageVersion", "readme", "version"}
EVENT_KEYS = {"content", "createdAt", "entityUuid", "parentUuid", "uuid"}
Q_COMMON = {"annotations", "eventType", "questionType", "requiredPhaseUuid", "tagUuids", "text", "title"}
ADD_KEYS = {
    "AddKnowledgeModelEvent": {"annotations", "eventType"},
    "AddChapterEvent": {"annotations", "eventType", "text", "title"},
    "AddAnswerEvent": {"advice", "annotations", "eventType", "label", "metricMeasures"},
    "AddChoiceEvent": {"annotations", "eventType", "label"},
    "AddTagEvent": {"annotations", "color", "description", "eventType", "name"},
    "AddMetricEvent": {"abbreviation", "annotations", "description", "eventType", "title"},
    "AddPhaseEvent": {"annotations", "description", "eventType", "title"},
    "AddIntegrationEvent": {"allowCustomReply", "annotations", "eventType", "integrationType", "name",
                            "requestAllowEmptySearch", "requestBody", "requestHeaders", "requestMethod",
                            "requestUrl", "responseItemTemplate", "responseItemTemplateForSelection",
                            "responseListField", "testQ", "testResponse", "testVariables", "variables"},
}
Q_KEYS = {
    "OptionsQuestion": Q_COMMON,
    "MultiChoiceQuestion": Q_COMMON,
    "ListQuestion": Q_COMMON,
    "ValueQuestion": Q_COMMON | {"validations", "valueType"},
    "IntegrationQuestion": Q_COMMON | {"integrationUuid", "variables"},
}
# Which entity kinds may sit under which parent kinds.
PARENTS = {
    "chapter": {"km"}, "tag": {"km"}, "metric": {"km"}, "phase": {"km"}, "integration": {"km"},
    "question": {"chapter", "answer", "question"},  # question parent only for ListQuestion items
    "answer": {"question"}, "choice": {"question"},
}
KIND = {"AddKnowledgeModelEvent": "km", "AddChapterEvent": "chapter", "AddQuestionEvent": "question",
        "AddAnswerEvent": "answer", "AddChoiceEvent": "choice", "AddTagEvent": "tag",
        "AddMetricEvent": "metric", "AddPhaseEvent": "phase", "AddIntegrationEvent": "integration"}
ROOT = "00000000-0000-0000-0000-000000000000"


def replay(events, state, err, where):
    """state: entityUuid -> {kind, parent, qtype, content}."""
    for i, e in enumerate(events):
        loc = f"{where} event {i} ({e.get('uuid')})"
        if set(e) != EVENT_KEYS:
            err(f"{loc}: event keys {sorted(set(e) ^ EVENT_KEYS)} differ from the usual set")
            continue
        c, ent, par = e["content"], e["entityUuid"], e["parentUuid"]
        et = c.get("eventType", "")
        if et.startswith("Add"):
            if et == "AddQuestionEvent":
                want = Q_KEYS.get(c.get("questionType"))
                if want is None:
                    err(f"{loc}: unknown questionType {c.get('questionType')}"); continue
            else:
                want = ADD_KEYS.get(et)
                if want is None:
                    err(f"{loc}: unknown eventType {et}"); continue
            if set(c) != want:
                err(f"{loc}: {et} content keys differ from existing entries: "
                    f"missing {sorted(want - set(c))}, extra {sorted(set(c) - want)}")
            if ent in state:
                err(f"{loc}: {ent} is added twice")
            kind = KIND[et]
            if kind == "km":
                if par != ROOT: err(f"{loc}: knowledge model parent must be {ROOT}")
            else:
                pk = state.get(par, {}).get("kind")
                if pk not in PARENTS[kind]:
                    err(f"{loc}: {kind} {ent} has parent {par} of kind {pk}")
                elif kind == "question" and pk == "question" and state[par]["qtype"] != "ListQuestion":
                    err(f"{loc}: question nested directly under a non-list question")
                elif kind == "answer" and state[par]["qtype"] != "OptionsQuestion":
                    err(f"{loc}: answer under a {state[par]['qtype']}")
                elif kind == "choice" and state[par]["qtype"] != "MultiChoiceQuestion":
                    err(f"{loc}: choice under a {state[par]['qtype']}")
            state[ent] = {"kind": kind, "parent": par, "qtype": c.get("questionType"), "content": c}
        elif et.startswith("Delete"):
            if ent not in state:
                err(f"{loc}: deletes {ent}, which does not exist"); continue
            if state[ent]["parent"] != par:
                err(f"{loc}: delete parentUuid {par} is not the entity's parent {state[ent]['parent']}")
            doomed = {ent}
            changed = True
            while changed:
                changed = False
                for u, s in state.items():
                    if u not in doomed and s["parent"] in doomed:
                        doomed.add(u); changed = True
            for u in doomed: del state[u]
        elif et.startswith("Move"):
            if ent not in state:
                err(f"{loc}: moves {ent}, which does not exist"); continue
            if state[ent]["parent"] != par:
                err(f"{loc}: move parentUuid {par} is not the entity's parent {state[ent]['parent']}")
            tgt = c.get("targetUuid")
            kind = state[ent]["kind"]
            tk = state.get(tgt, {}).get("kind")
            if tk not in PARENTS.get(kind, set()):
                err(f"{loc}: cannot move {kind} {ent} under {tgt} of kind {tk}"); continue
            node = tgt
            while node in state:
                if node == ent:
                    err(f"{loc}: moves {ent} under its own descendant"); break
                node = state[node]["parent"]
            state[ent]["parent"] = tgt
        elif et.startswith("Edit"):
            if ent not in state:
                err(f"{loc}: edits {ent}, which does not exist"); continue
            for k, v in c.items():
                if k == "eventType" or k == "questionType": continue
                if not (isinstance(v, dict) and "changed" in v):
                    err(f"{loc}: edit field {k} is not of the form {{changed, value}}"); continue
                if v["changed"]:
                    state[ent]["content"] = dict(state[ent]["content"], **{k: v.get("value")})
        else:
            err(f"{loc}: unknown eventType {et}")
    # Cross-references.
    kinds = lambda k: {u for u, s in state.items() if s["kind"] == k}
    tags, phases, ints = kinds("tag"), kinds("phase"), kinds("integration")
    for u, s in state.items():
        c = s["content"]
        if s["kind"] == "question":
            for t in c.get("tagUuids") or []:
                if t not in tags: err(f"{where}: question {u} uses unknown tag {t}")
            p = c.get("requiredPhaseUuid")
            if p is not None and p not in phases: err(f"{where}: question {u} uses unknown phase {p}")
            if s["qtype"] == "IntegrationQuestion" and c.get("integrationUuid") not in ints:
                err(f"{where}: question {u} uses unknown integration")


SCHEMA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema", "kmp_schema_v20.json")


def validate_with_schema(events):
    """Check new events against the official DSW KM package schema (metamodel 20).
    Source: https://github.com/ds-wizard/dsw-schemas/blob/master/schemas/km-package/kmp_schema_v20.json"""
    try:
        import jsonschema
    except ImportError:
        print("  (jsonschema not installed: skipping schema validation of new events)")
        return None
    with open(SCHEMA, encoding="utf-8") as f:
        s = json.load(f)
    event_schema = {"$defs": s["$defs"], **s["$defs"]["Event"]}
    validator = jsonschema.Draft202012Validator(event_schema)
    for e in events:
        problems = list(validator.iter_errors(e))
        if problems:
            return f"new event {e.get('uuid')} does not match the DSW schema: {problems[0].message[:300]}"
    return None


def check(path, base=None):
    errors = []
    err = lambda m: errors.append(m)
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except Exception as ex:
        return [f"not valid JSON: {ex}"], {}
    if set(d) != TOP_KEYS: err(f"top-level keys differ: {sorted(set(d) ^ TOP_KEYS)}")
    if d.get("metamodelVersion") != 20: err("top-level metamodelVersion is not 20")
    pkgs = d.get("packages") or []
    if not pkgs: return errors + ["no packages"], {}
    last = pkgs[-1]
    if (d.get("id"), d.get("version")) != (last.get("id"), last.get("version")):
        err(f"top-level id/version {d.get('id')} {d.get('version')} does not match "
            f"last package {last.get('id')} {last.get('version')}")
    seen_versions, state, prev = set(), {}, None
    for n, p in enumerate(pkgs):
        where = f"package {p.get('version')}"
        if set(p) != PKG_KEYS: err(f"{where}: package keys differ: {sorted(set(p) ^ PKG_KEYS)}")
        if p.get("metamodelVersion") != 20: err(f"{where}: metamodelVersion is not 20")
        if p.get("id") != d.get("id"): err(f"{where}: id differs from top-level id")
        if p.get("version") in seen_versions: err(f"{where}: version used twice")
        seen_versions.add(p.get("version"))
        if prev is not None and p.get("previousPackageVersion") != prev.get("version"):
            err(f"{where}: previousPackageVersion {p.get('previousPackageVersion')} "
                f"should be {prev.get('version')}")
        ids = [e.get("uuid") for e in p.get("events", [])]
        if len(ids) != len(set(ids)): err(f"{where}: duplicate event uuids")
        evs = p.get("events", [])
        if evs and evs[0].get("content", {}).get("eventType") == "AddKnowledgeModelEvent":
            state = {}  # this package re-adds the whole model
        replay(evs, state, err, where)
        prev = p
    stats = {"questions": sum(1 for s in state.values() if s["kind"] == "question"),
             "phases": sum(1 for s in state.values() if s["kind"] == "phase"),
             "with phase": sum(1 for s in state.values()
                               if s["kind"] == "question" and s["content"].get("requiredPhaseUuid")),
             "version": d.get("version")}
    if base:
        with open(base, encoding="utf-8") as f:
            b = json.load(f)
        newp = {p["version"]: p for p in pkgs}
        # Validate events added since the base against the official DSW schema.
        base_uuids = {e["uuid"] for bp in b["packages"] for e in bp["events"]}
        added = [e for p in pkgs for e in p["events"] if e.get("uuid") not in base_uuids]
        schema_err = validate_with_schema(added)
        if schema_err: err(schema_err)
        for bp in b["packages"]:
            np_ = newp.get(bp["version"])
            if np_ is None:
                err(f"package {bp['version']} from the base file is missing"); continue
            if bp["events"] and bp["events"] != np_["events"][:len(bp["events"])]:
                err(f"package {bp['version']}: existing events were changed (only append new ones)")
    return errors, stats


if __name__ == "__main__":
    args, base = sys.argv[1:], None
    if "--base" in args:
        i = args.index("--base"); base = args[i + 1]; del args[i:i + 2]
    # Problems already present in the base file are reported as known issues,
    # not failures, so the check only fails on problems a change introduces.
    known = set(check(base)[0]) if base else set()
    failed = False
    for path in args:
        errors, stats = check(path, base)
        new = [m for m in errors if m not in known]
        old = [m for m in errors if m in known]
        print(f"{path}: {'FAILED' if new else 'OK'} {stats}")
        for m in new[:200]: print("  - NEW:", m)
        for m in old: print("  - known issue (already in base):", m)
        failed |= bool(new)
    sys.exit(1 if failed else 0)
