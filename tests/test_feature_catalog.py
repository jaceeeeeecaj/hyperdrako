"""feature_catalog.py must agree with the rules (ko1_features.REGISTRY), the modules (out/modbuild.py) and the live settings (ko1_cfg)."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out")]


def test_catalog_covers_everything_and_copies_the_rules():
    import feature_catalog as fc
    import ko1_features as kf
    import modbuild
    c = fc.catalog()
    for dev in ("mouse", "dongle"):
        ids = {f["id"]: f for f in c["devices"][dev]["features"] if f["status"] != "planned"}
        assert set(ids) == set(kf.REGISTRY[dev]), (dev, set(ids) ^ set(kf.REGISTRY[dev]))
        for fid, f in ids.items():
            r = kf.REGISTRY[dev][fid]
            assert f["needs"] == list(r.get("needs", ())) and f["conflicts"] == list(r.get("conflicts", ())) and f["in_main_build"] == r["main"], fid
            assert f["selectable"] == (f["status"] in ("current", "experimental"))
            for x in f["replaced_by"]:
                base = x.split(" ")[0]
                assert base in ids or base in fc.PLANNED or base.replace("-module", "") in ("abs", "rx") or base in [p for p in fc.PLANNED], (fid, x)
    mouse = {f["id"]: f for f in c["devices"]["mouse"]["features"]}
    for m in modbuild.MODULES:                                   # every module is selectable and has its options listed under the module's own keys
        assert mouse[m]["family"] == "module" and (mouse[m]["selectable"] or mouse[m]["status"] == "rejected"), m      # (rejected: kept buildable for reference, not offered)
        impl = {f"{m}.impl"} if m in modbuild.IMPL_C_DEFAULT + modbuild.IMPL_ASM_DEFAULT else set()   # (the C / assembly choice: modbuild.impl_of)
        assert set(mouse[m]["options"]) == set(modbuild.MODULES[m].options) | impl, m
    for f in mouse.values():                                    # legacy features are never offered, and always say what replaces them
        if f["status"] == "legacy":
            assert f["replaced_by"] and not f["selectable"], f["id"]
    assert {f["id"] for f in mouse.values() if f["family"] == "module" and f["status"] != "planned"} == set(modbuild.MODULES)


def test_settings_named_in_the_catalog_exist_in_ko1_cfg():
    import feature_catalog as fc
    import ko1_cfg
    known = {r["name"] for r in ko1_cfg.registry()} if hasattr(ko1_cfg, "registry") else None
    if known is None:
        return
    for s in fc.catalog()["settings"]:
        assert s["name"] in known, s


def test_generated_files_are_current():
    import feature_catalog as fc
    c = fc.catalog()
    assert json.load(open(os.path.join(ROOT, "FEATURES.json"))) == json.loads(json.dumps(c)), "run: python feature_catalog.py --write"
    assert open(os.path.join(ROOT, "FEATURES.md")).read() == fc.markdown(c)


def test_option_specs():
    """Every option of every offered feature has exactly one structured spec (option_specs.py), with a valid default; the schema is versioned."""
    import feature_catalog as fc
    import option_specs
    c = fc.catalog()
    assert option_specs.check(c) == []
    assert c["option_schema"] == {"version": option_specs.SCHEMA_VERSION, "min_reader": option_specs.MIN_READER}
    assert option_specs.MIN_READER <= option_specs.SCHEMA_VERSION
    for d in c["devices"].values():
        for f in d["features"]:
            for sp in f.get("option_specs", []):
                assert sp["type"] in ("choice", "int", "bool") and sp["level"] in ("basic", "advanced") and sp["feature"] == f["id"], sp["key"]

