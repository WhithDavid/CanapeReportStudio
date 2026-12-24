"""Exercise the actual Windows worker protocol with no Vector library or equipment."""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import asap_session as api


def fake_dll(project):
    dll = Mock()
    def directory(handle, buf, size):
        buf.value = api.ansi(project)
        return True
    def idle(handle, state):
        state._obj.value = 0
        return True
    dll.Asap3GetProjectDirectory.side_effect = directory
    dll.Asap3GetMeasurementState.side_effect = idle
    return dll


def fake_worker(pipe, path, project):
    # Executed inside the spawned child. Never load a DLL or take the real mutex.
    dll = fake_dll(project)
    def submit(handle, module, script_file, script):
        assert module == 65535 and script_file is True
        return True
    dll.Asap3ExecuteScript.side_effect = submit
    with patch.object(api, 'mutex', nullcontext), patch.object(api.c, 'WinDLL', return_value=dll, create=True):
        api.worker(pipe, path, project)


class SessionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve()
        self.dll = fake_dll(self.project)

    def test_one_handle_per_batch_and_no_close_canape(self):
        dll = self.dll
        with api.connected(dll, self.project) as request:
            for _ in range(2):
                request(None)
                request(self.project/'render.cns')
        dll.Asap3Init5.assert_called_once()
        self.assertEqual(dll.Asap3GetMeasurementState.call_count, 4)
        self.assertEqual(dll.Asap3GetProjectDirectory.call_count, 4)
        self.assertEqual(dll.Asap3ExecuteScript.call_count, 2)
        dll.Asap3Exit2.assert_called_once()
        self.assertIs(dll.Asap3Exit2.call_args.args[-1], False)

    def test_preflight_does_not_authorize_changed_project_or_active_measurement(self):
        for change in ('project','state'):
            dll = fake_dll(self.project)
            with self.assertRaises(RuntimeError), api.connected(dll, self.project) as request:
                request(None)
                if change == 'project':
                    dll.Asap3GetProjectDirectory.side_effect = fake_dll(self.project.parent).Asap3GetProjectDirectory.side_effect
                else:
                    dll.Asap3GetMeasurementState.side_effect = lambda h, s: True  # unknown (-1)
                request(self.project/'render.cns')
            dll.Asap3ExecuteScript.assert_not_called()
            dll.Asap3Exit2.assert_called_once()

    def test_init_failure_no_retry(self):
        dll = self.dll
        dll.Asap3Init5.return_value = False
        dll.Asap3GetLastError.return_value = 16
        with self.assertRaisesRegex(RuntimeError, 'error=16'), api.connected(dll, self.project):
            self.fail()
        dll.Asap3Init5.assert_called_once()
        dll.Asap3Exit2.assert_not_called()

    def test_spawned_session_is_lazy_and_reused(self):
        with patch.object(api, 'worker', fake_worker), patch.object(api.env, 'resolve_api', return_value='fake'), api.Session() as session:
            self.assertIsNone(session.proc)
            for i in range(2):
                folder = self.project/str(i)
                folder.mkdir()
                script = folder/'render.cns'
                script.touch()
                session.probe(self.project, folder/'preflight.txt', None)
                if not i:
                    pid = session.proc.pid
                self.assertEqual(pid, session.proc.pid)
                result = session.probe(self.project, folder/'submission.txt', script)
                self.assertIn('MeasurementState=0', result)

    def test_timeout_poison_session(self):
        session = api.Session()
        session.proc, session.pipe = Mock(), Mock()
        session.project = self.project
        session.pipe.poll.return_value = False
        for expected in ('超时','已中止'):
            with self.assertRaisesRegex(RuntimeError, expected):
                session.probe(self.project, self.project/'check.txt', None)
        session.pipe.send.assert_called_once()
