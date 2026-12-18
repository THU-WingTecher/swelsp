import threading
import time
from types import SimpleNamespace
import pytest


def test_hung_lsp_returns_partial_trace_before_client_deadline(tmp_path, monkeypatch):
    pytest.importorskip('solidlsp')
    from solidlsp.ls_process import LanguageServerProcess
    from serena_agent import bridge, operators
    from swelsp_core.hooks.trace import enrich_trace, MSE_TRACE
    obj=LanguageServerProcess.__new__(LanguageServerProcess)
    obj._request_timeout=None;obj._request_id_lock=threading.Lock();obj._response_handlers_lock=threading.Lock()
    obj.request_id=1;obj._pending_requests={};sent=[];obj._send_payload=sent.append
    class LS:
        def request_document_symbols(self,path):return obj.send_request('textDocument/documentSymbol',{})
    class Retriever:
        def get_language_server(self,path):return LS()
    monkeypatch.setattr(operators,'_retriever',lambda agent:Retriever())
    monkeypatch.setenv('SERENA_TRACE_LSP_BUDGET_S','.03')
    p=tmp_path/'sample.py';p.write_text('def greet():\n    raise ValueError("boom")\n')
    agent=SimpleNamespace(get_active_project_or_raise=lambda:SimpleNamespace(project_root=str(tmp_path)))
    body=f'Traceback (most recent call last):\n  File "{p}", line 2, in greet\n    raise ValueError("boom")\nValueError: boom\n'
    start=time.monotonic();response=bridge._dispatch(agent,'analyze_trace',{'body':body})
    assert time.monotonic()-start<1
    assert 'TRACE FRAMES' in response and '[trace_lsp_budget_exhausted]' in response
    assert any(x.get('method')=='$/cancelRequest' for x in sent)
    result=enrich_trace(body,command='pytest',returncode=1,policy=MSE_TRACE,worktree=str(tmp_path),analyze=lambda _: (0,response))
    assert result.fired and result.failed and result.output.startswith(body)
