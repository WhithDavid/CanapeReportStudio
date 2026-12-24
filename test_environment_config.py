import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import environment_config as env

class EnvironmentTests(unittest.TestCase):
    def test_probe_receives_api_directory(self):
        import workflow
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            manifest={'probe':'bridge.exe','project':tmp}
            result=SimpleNamespace(returncode=0,stdout=('MeasurementState=0\nConnectedProjectDirectory='+tmp+'\n').encode(),stderr=b'')
            with patch.object(env,'load',return_value={'api':'D:/CANape/API/CANapAPI64.dll'}),patch.object(workflow.subprocess,'run',return_value=result) as run:
                workflow.bridge_probe(manifest,Path(tmp)/'log.txt')
                self.assertEqual(run.call_args.kwargs['env']['CANAPE_API_DIR'],str(Path('D:/CANape/API')))
    def test_config_roundtrip_and_whitelist(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(env,'CONFIG',Path(tmp)/'environment.json'):
            data=env.defaults();data.update(api='D:/测试/CANapAPI64.dll',mf4='private')
            env.save(data)
            self.assertEqual(env.load()['api'],data['api'])
            self.assertNotIn('mf4',env.load())
    def test_bad_pe(self):
        with tempfile.TemporaryDirectory() as tmp:
            file=Path(tmp)/'bad';file.write_bytes(b'not a PE')
            with self.assertRaises(ValueError):env.machine(file)
