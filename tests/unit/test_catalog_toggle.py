from pathlib import Path
import importlib.util

MODULE = Path(__file__).resolve().parents[2] / 'src' / 'dart_agent' / 'agent' / 'catalog_toggle.py'
spec = importlib.util.spec_from_file_location('catalog_toggle', MODULE)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

SAMPLE = '''<html><head></head><body><section id="dart-catalog" aria-label="search"><div>123</div></section>
<script>(()=>{'use strict';const root=document.getElementById('dart-catalog');function load(){} load();})();</script></body></html>'''

def test_collapsed_and_button():
    result = mod.make_collapsible(SAMPLE)
    assert 'id="dc-help-toggle"' in result
    assert '<section id="dart-catalog" aria-label="search" hidden>' in result
    assert 'aria-expanded="false"' in result
    assert '#dart-catalog[hidden]{display:none!important}' in result
    assert "root.addEventListener('dart-catalog-open'" in result

def test_repeat_is_idempotent():
    first = mod.make_collapsible(SAMPLE)
    assert mod.make_collapsible(first) == first

def test_invalid_page_rejected():
    import pytest
    with pytest.raises(ValueError):
        mod.make_collapsible('<html><body></body></html>')
