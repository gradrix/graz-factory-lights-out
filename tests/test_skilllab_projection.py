import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ops.skilllab import projection, validity, view


class Projection(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        rows=[dict(task='private',family='f',arm=i,repeat=0,score=i,valid=True,passed=bool(i),
                   tokens=40,active=2,wall=3,pause=0,queue=0) for i in range(2)]
        self.payload=projection.export(validity.analyze(rows,rows),'a'*40,'b'*40,100)
        self.file=self.root/'validity.json'

    def test_scoped(self):
        self.payload['untrusted']='never echo'
        self.file.write_text(json.dumps(self.payload))
        result=projection.load(self.root,now=101)
        self.assertNotIn('private',str(result))
        self.assertNotIn('never echo',str(result))
        self.assertEqual(result['quality'],[1,1,1])
        self.assertEqual(result['matched'],1)
        self.assertEqual(result['status'],'exploratory')
        with patch.object(view,'LAB',self.root), patch.object(projection.time,'time',return_value=101):
            data=view.data()
            self.assertEqual(data['validity'],result)
            page=view.page(data)
            self.assertIn('Revision evidence',page)
            self.assertIn('100.00',page)
            self.assertNotIn('never echo',page)

    def test_stale_and_invalid(self):
        self.assertIsNone(projection.load(self.root))
        self.file.write_text(json.dumps(self.payload))
        self.assertEqual(projection.load(self.root,now=100000),{'status':'stale'})
        for value in ('{','{}','[]',json.dumps(dict(self.payload,matched=500)),
                      json.dumps(dict(self.payload,quality=[float('nan')]*3)),
                      json.dumps(dict(self.payload,verdict='beneficial'))):
            self.file.write_text(value)
            self.assertEqual(projection.load(self.root,now=101),{'status':'invalid'})

    def test_dashboard_uses_same_values(self):
        from unittest.mock import Mock
        from ops.factory import flow
        root=self.root/'skills-lab'
        root.mkdir()
        (root/'validity.json').write_text(json.dumps(self.payload))
        cache=Mock()
        cache.get.return_value=dict(at=100,requests=[],infra={})
        with patch.object(flow,'HOME',self.root), patch.object(flow.time,'time',return_value=101), \
                patch.object(flow.subprocess,'run') as invoke:
            invoke.return_value=Mock(returncode=0,stdout='Hermes ready. Tools disabled.\nReady')
            status,result=flow.Observer().ask('Revision?',cache)
            self.assertEqual(status,200)
            expected=projection.load(root)
            self.assertEqual(result['facts']['skill_revision'],expected)
            self.assertEqual(json.loads(invoke.call_args.kwargs['input'])['dashboard']['skill_revision'],expected)
