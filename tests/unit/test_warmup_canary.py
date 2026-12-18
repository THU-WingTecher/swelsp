import json
from serena_agent.warmup import first_symbol, valid_symbols


def test_canary_prefers_class_over_package():
    raw=json.dumps({'Package':['a.b'],'Class':['Version']})
    assert valid_symbols(raw)
    assert first_symbol(raw)=='Version'


def test_empty_and_package_only_are_not_canaries():
    for raw in ['{}','[]','Error executing tool','{"Package":["a.b"]}']:
        assert first_symbol(raw) is None


def test_legacy_canary_shape():
    assert first_symbol('[{"kind":5,"name_path":"Foo"}]')=='Foo'


def test_ruby_module_is_usable_but_callback_is_not():
    from serena_agent.warmup import first_symbol
    assert first_symbol('{"Module":["Fastlane"]}')=='Fastlane'
    assert first_symbol('{"Function":["arr.map() callback"]}') is None


def test_probe_candidates_match_project_language(tmp_path):
    import subprocess
    from serena_agent.warmup import candidates
    subprocess.run(['git','init','-q',str(tmp_path)],check=True)
    (tmp_path/'.serena').mkdir()
    (tmp_path/'.serena/project.yml').write_text('languages: [rust]\n')
    (tmp_path/'test.py').write_text('def fixture(): pass')
    (tmp_path/'main.rs').write_text('fn main() {}')
    assert candidates(tmp_path)==['main.rs']
