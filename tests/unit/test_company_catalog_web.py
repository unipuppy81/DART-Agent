from dart_agent.agent.company_catalog_web import inject_catalog, lookup_catalog


class FakeCursor:
    def __init__(self, database):
        self.database = database
        self.index = 0
        self.calls = []
        self.responses = [
            [{'category': 'full', 'n': 1954}, {'category': 'partial', 'n': 458}, {'category': 'unavailable', 'n': 148}],
            [{'n': 1}],
            [{'corp_code': '00126380', 'corp_name': '삼성전자', 'stock_code': '005930', 'cfs_pass': True, 'ofs_pass': True, 'category': 'full'}],
        ]
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def execute(self, sql, params):
        self.calls.append((sql, params))
    def fetchall(self):
        result = self.responses[self.index]
        self.index += 1
        return result
    def fetchone(self):
        result = self.responses[self.index][0]
        self.index += 1
        return result


class FakeConn:
    def __init__(self): self.cur = FakeCursor(self)
    def cursor(self, **kwargs): return self.cur


def test_counts_query_and_search_params():
    conn = FakeConn()
    response = lookup_catalog(conn, search='삼성전자', category='full')
    assert response['counts'] == {'full': 1954, 'partial': 458, 'unavailable': 148}
    assert response['total_companies'] == 2560
    assert response['matched'] == 1
    assert response['items'][0]['stock_code'] == '005930'
    assert len(conn.cur.calls) == 3
    assert all('2025' not in sql for sql, _ in conn.cur.calls)
    assert '삼성전자' not in conn.cur.calls[1][0]
    assert '삼성전자' in conn.cur.calls[1][1]


def test_search_wildcard_escaped():
    conn = FakeConn()
    lookup_catalog(conn, search=r'LG_%%')
    params = conn.cur.calls[1][1]
    assert params[3] == r'%LG\_\%\%%'


def test_reject_bad_category_and_page():
    import pytest
    with pytest.raises(ValueError): lookup_catalog(FakeConn(), category='pass;DROP TABLE x')
    with pytest.raises(ValueError): lookup_catalog(FakeConn(), page=0)


def test_injection_keeps_existing_html_and_is_idempotent():
    html = '<html><head></head><body><main><h1>나의 채팅</h1></main><script>const x=1;</script></body></html>'
    result = inject_catalog(html)
    assert '나의 채팅' in result and 'const x=1;' in result
    assert 'id="dart-catalog"' in result
    assert 'api/v1/company-catalog' in result
    assert inject_catalog(result) == result


def test_installer_safe_repeated(tmp_path):
    from importlib.util import spec_from_file_location, module_from_spec
    from pathlib import Path
    source = Path(__file__).resolve().parents[2] / 'tools' / 'install_company_catalog.py'
    spec = spec_from_file_location('install_company_catalog', source)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    f = tmp_path / 'apps' / 'api' / 'financial_app.py'
    f.parent.mkdir(parents=True)
    original = 'from fastapi import FastAPI\napp = FastAPI()\n_PAGE="<body></body>"\n'
    f.write_text(original, encoding='utf-8')
    assert '완료' in module.install(tmp_path)
    assert '이미 설치' in module.install(tmp_path)
    assert f.read_text(encoding='utf-8').count(module.MARKER) == 1
    assert f.with_suffix('.py.bak_company_catalog').read_text(encoding='utf-8') == original
