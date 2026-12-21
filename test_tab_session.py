"""Disposable authenticated dashboard lifecycle tests; no real projects or browser."""
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
import dashboard
import lifecycle_install
import setup_desktop

A="a"*32
B="b"*32
C="c"*32
API=SimpleNamespace(GuiError=ValueError)


class DocumentLifetimes(unittest.TestCase):
    def setUp(self):
        self.now=100.0
        patcher=patch.object(dashboard.time,"monotonic",lambda:self.now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.session=dashboard.Session(API,None)
        self.session.launch_code=None

    def advance(self,seconds):
        self.now+=seconds

    def attach(self,doc):
        return self.session.handle({"action":"attach_document","document":doc})

    def detach(self,doc):
        return self.session.handle({"action":"detach_document","document":doc})

    def test_reload_with_both_arrival_orders_and_duplicate_departures(self):
        self.assertTrue(self.attach(A)["attached"])
        self.detach(A)
        deadline=self.session.document_deadline
        self.advance(1)
        self.detach(A)
        self.assertEqual(self.session.document_deadline,deadline)
        self.assertTrue(self.attach(B)["attached"])
        self.assertIsNone(self.session.document_deadline)
        self.assertTrue(self.attach(C)["attached"])
        self.detach(B)
        self.advance(dashboard.DOCUMENT_GRACE+1)
        self.assertFalse(self.session.should_stop())
        self.assertEqual(self.session.documents,{C})
        self.detach(C)
        self.advance(dashboard.DOCUMENT_GRACE-1)
        self.assertFalse(self.session.should_stop())
        self.advance(1)
        self.assertTrue(self.session.should_stop())
        self.assertTrue(self.session.quit)

    def test_late_attach_is_not_resurrected_or_allowed_after_grace(self):
        self.detach(A)
        deadline=self.session.document_deadline
        self.advance(1)
        self.assertEqual(self.attach(A),{"attached":False})
        self.assertEqual(self.session.documents,set())
        self.assertEqual(self.session.document_deadline,deadline)
        self.advance(dashboard.DOCUMENT_GRACE)
        with self.assertRaises(dashboard.Problem):self.attach(B)
        self.assertTrue(self.session.should_stop())

    def test_busy_work_finishes_without_interruption_after_last_tab(self):
        self.attach(A)
        self.session.task={"state":"busy"}
        self.detach(A)
        self.advance(dashboard.DOCUMENT_GRACE+1)
        self.assertFalse(self.session.should_stop())
        self.assertFalse(self.session.cancel.is_set())
        self.assertTrue(self.attach(B)["attached"])
        self.detach(B)
        self.advance(dashboard.DOCUMENT_GRACE+1)
        self.assertFalse(self.session.should_stop())
        with self.assertRaises(dashboard.Problem):self.session.handle({"action":"close"})
        self.session.task={"state":"done"}
        self.assertTrue(self.session.should_stop())
        self.assertFalse(self.session.cancel.is_set())

    def test_missing_departure_retains_idle_timeout_and_separate_session(self):
        other=dashboard.Session(API,None)
        other.launch_code=None
        other.handle({"action":"attach_document","document":A})
        self.attach(A)
        self.detach(A)
        self.advance(dashboard.DOCUMENT_GRACE+1)
        self.assertTrue(self.session.should_stop())
        self.assertFalse(other.should_stop())
        self.assertEqual(other.documents,{A})
        self.advance(dashboard.IDLE_TIMEOUT)
        self.assertTrue(other.should_stop())

    def test_receipt_replacement_drains_busy_session_but_ignores_temporary_absence(self):
        with tempfile.TemporaryDirectory(prefix="pm-tab-test-") as home:
            root=Path(home)
            receipt=root/lifecycle_install.RECEIPT
            self.session.instance=A
            with patch.object(lifecycle_install,"location",return_value=root):
                self.assertEqual(self.session.installation_state(),"unavailable")
                self.assertFalse(self.session.should_stop())
                receipt.write_text(json.dumps({"instance":A}),encoding="utf-8")
                self.attach(A)
                receipt.unlink()
                self.assertFalse(self.session.should_stop())
                self.assertTrue(self.attach(B)["attached"])
                receipt.write_text(json.dumps({"instance":A}),encoding="utf-8")
                self.assertFalse(self.session.should_stop())
                self.session.task={"state":"busy"}
                receipt.write_text(json.dumps({"instance":B}),encoding="utf-8")
                self.assertFalse(self.session.should_stop())
                with self.assertRaises(dashboard.Problem):self.attach(C)
                self.assertFalse(self.session.cancel.is_set())
                self.session.task={"state":"done"}
                self.assertTrue(self.session.should_stop())

    def test_invalid_document_messages_do_not_extend_idle_time(self):
        last=self.session.last
        self.advance(1)
        for message in ({"action":"attach_document","document":"a"},
                        {"action":"detach_document","document":A,"other":True},
                        {"action":"detach_document","document":123}):
            with self.assertRaises(dashboard.Problem):self.session.handle(message)
            self.assertEqual(self.session.last,last)
        self.assertIsNone(self.session.document_deadline)

    def test_setup_probe_is_single_use_and_upgrade_guard_preserves_list_and_ready(self):
        with patch.dict(os.environ,{"PROJECT_MONITOR_SETUP_PROBE":"fictional-probe"}):
            session=dashboard.Session(SimpleNamespace(GuiError=ValueError,list_folders=lambda:[]),None)
            self.assertNotIn("PROJECT_MONITOR_SETUP_PROBE",os.environ)
        session.instance=A
        with tempfile.TemporaryDirectory(prefix="pm-ready-test-") as home:
            runtime=Path(home)/"runtime"
            runtime.mkdir()
            (runtime/lifecycle_install.RECEIPT).write_text(json.dumps({"instance":A}),encoding="utf-8")
            with patch.object(lifecycle_install,"location",return_value=runtime), \
                    patch.object(setup_desktop,"confirm_ready",create=True) as confirm:
                with self.assertRaises(dashboard.Problem):session.handle({"action":"ready"})
                self.assertTrue(session.handle({"action":"list"})["setupProbe"])
                self.assertNotIn("fictional-probe",str(session.handle({"action":"list"})))
                (runtime.parent/".upgrading").touch()
                with self.assertRaisesRegex(dashboard.Problem,"Setup is verifying"):
                    session.handle({"action":"pick"})
                self.assertTrue(session.handle({"action":"list"})["setupProbe"])
                with self.assertRaises(dashboard.Problem):session.handle({"action":"ready","extra":True})
                self.assertEqual(session.handle({"action":"ready"}),{})
                confirm.assert_called_once_with(A,"fictional-probe")
                self.assertFalse(session.handle({"action":"list"})["setupProbe"])
                with self.assertRaises(dashboard.Problem):session.handle({"action":"ready"})


class DocumentHTTP(unittest.TestCase):
    def test_two_authenticated_documents_close_only_after_last_departure(self):
        with patch.object(dashboard,"DOCUMENT_GRACE",0.12):
            server=dashboard.create_server(API,None)
            server.timeout=0.02
            thread=threading.Thread(target=dashboard.serve,args=(server,lambda url:None),daemon=True)
            thread.start()
            def stop():
                server.session.quit=True
                thread.join(2)
            self.addCleanup(stop)

            def request(path,body,access,origin=None):
                connection=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=2)
                try:
                    encoded=json.dumps(body) if body is not None else b""
                    connection.request("POST",path,encoded,{"Origin":origin or server.site,
                        "Content-Type":"application/json","X-Project-Monitor":access})
                    response=connection.getresponse()
                    return response.status,json.loads(response.read())
                finally:
                    connection.close()

            status,activated=request("/activate",None,server.session.launch_code)
            self.assertEqual(status,200)
            access=activated["access"]
            def send(action,doc,token=access,origin=None):
                return request("/control",{"action":action,"document":doc},token,origin)
            last=server.session.last
            self.assertEqual(send("attach_document",A,"incorrect")[0],403)
            self.assertEqual(send("detach_document",B,origin="https://foreign.invalid")[0],403)
            self.assertEqual(server.session.last,last)
            self.assertEqual(server.session.documents,set())
            self.assertEqual(send("attach_document",A),(200,{"attached":True}))
            self.assertEqual(send("attach_document",B),(200,{"attached":True}))
            self.assertEqual(send("detach_document",A),(200,{}))
            time.sleep(0.22)
            self.assertTrue(thread.is_alive())
            self.assertEqual(server.session.documents,{B})
            self.assertEqual(send("detach_document",B),(200,{}))
            thread.join(2)
            self.assertFalse(thread.is_alive())


if __name__=="__main__":
    unittest.main()
