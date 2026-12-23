import importlib.util
from pathlib import Path


def test_patcher_is_repeatable_and_preserves_chat():
    source = Path(__file__).resolve().parents[2] / "tools/install_analysis_agent.py"
    spec = importlib.util.spec_from_file_location("agent_install", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    chat = '''from dart_agent.agent.postgres_financial import PostgresFinancialRepository
class AskBody:
    mode: Literal["local", "rules"] = "local"
def a(body, repository):
            if body.mode == "local":
                return answer_with_local_llm(repository, body.question,
def b(body, repository, expanded):
            if body.mode == "local":
                result = answer_with_local_llm(repository, expanded,
'''
    transformed = module.patch_api(chat)
    assert 'run_analysis_agent' in transformed
    assert transformed == module.patch_api(transformed)
    assert '"analysis"' in transformed
    assert module.patch_html('<option value="rules">규칙 기반</option>') == '<option value="rules">규칙 기반</option><option value="analysis">재무분석 Agent</option>'
