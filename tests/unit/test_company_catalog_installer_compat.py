from pathlib import Path
from importlib.util import module_from_spec, spec_from_file_location


def _installer():
    path = Path(__file__).resolve().parents[2] / 'tools' / 'install_company_catalog.py'
    spec = spec_from_file_location('catalog_installer_compat', path)
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_external_html_app(tmp_path):
    mod = _installer()
    api = tmp_path / 'apps/api/financial_app.py'
    html = tmp_path / 'apps/web/index.html'
    api.parent.mkdir(parents=True)
    html.parent.mkdir(parents=True)
    source = "from fastapi import FastAPI\napp = FastAPI()\nPAGE = Path('index.html')\n# PAGE.read_text(\n"
    page = '<!doctype html><html><head></head><body><main>기존 채팅</main></body></html>'
    api.write_text(source, encoding='utf-8')
    html.write_text(page, encoding='utf-8')
    assert '완료' in mod.install(tmp_path)
    assert '기존 채팅' in html.read_text(encoding='utf-8')
    assert 'id="dart-catalog"' in html.read_text(encoding='utf-8')
    assert 'mount_catalog(app)' in api.read_text(encoding='utf-8')
    assert '이미 설치' in mod.install(tmp_path)
    assert api.with_suffix('.py.bak_company_catalog').read_text(encoding='utf-8') == source
    assert html.with_suffix('.html.bak_company_catalog').read_text(encoding='utf-8') == page


def test_inline_html_legacy(tmp_path):
    mod = _installer()
    api = tmp_path / 'apps/api/financial_app.py'
    api.parent.mkdir(parents=True)
    api.write_text('from fastapi import FastAPI\napp = FastAPI()\n_PAGE="<body></body>"\n', encoding='utf-8')
    assert '완료' in mod.install(tmp_path)
    assert '_PAGE = inject_catalog(_PAGE)' in api.read_text(encoding='utf-8')
