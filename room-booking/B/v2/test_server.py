import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from datetime import datetime, timedelta

import server


class BookingTest(unittest.TestCase):
    def setUp(self):
        self.original = server.DATABASE
        self.tmp = tempfile.TemporaryDirectory(dir=server.ROOT)
        server.DATABASE = Path(self.tmp.name) / 'test.sqlite3'
        server.initialize()
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.thread = threading.Thread(target=self.http.serve_forever, args=(0.01,))
        self.thread.start()
        self.day = (datetime.now(server.JST).date() + timedelta(days=1)).isoformat()
        self.add = dict(action='add', day=self.day, room=server.ROOMS[0]['id'],
                        start=540, end=600, people=1, title='定例', name='テスト')

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        server.DATABASE = self.original
        self.tmp.cleanup()

    def request(self, data=None, who='a', path='/api'):
        conn = HTTPConnection(*self.http.server_address, timeout=5)
        conn.request('GET' if data is None else 'POST', path,
                     None if data is None else json.dumps(data), {'X-Device': who * 64})
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response.status, json.loads(raw) if path.startswith('/api') else raw

    def bookings(self, who='a', mine=False):
        return self.request(who=who, path='/api?day=' + ('mine' if mine else self.day))[1]['bookings']

    def test_lifecycle(self):
        self.assertEqual(self.request(self.add)[0], 200)
        server.initialize()
        b, = self.bookings(mine=True)
        self.assertTrue(b['mine'])
        other, = self.bookings('b')
        self.assertFalse(other['mine'])
        self.assertNotIn('owner', other)
        self.assertFalse(self.bookings('b', True))
        edit = dict(b, action='edit', start=570, end=660, title='変更')
        cancel = dict(b, action='cancel')
        for data in (edit, cancel):
            self.assertEqual(self.request(data, 'b')[0], 403)
        self.assertEqual(self.request(edit)[0], 200)
        self.assertEqual(self.request(cancel)[0], 409)
        current, = self.bookings()
        self.assertEqual(current['title'], '変更')
        self.assertEqual(self.request(dict(current, action='cancel'))[0], 200)
        self.assertFalse(self.bookings())
        self.assertEqual(self.request(self.add)[0], 200)

    def test_concurrent(self):
        barrier = threading.Barrier(5)
        def submit(who):
            barrier.wait()
            return self.request(self.add, who)[0]
        with ThreadPoolExecutor(5) as pool:
            self.assertEqual(sorted(pool.map(submit, 'abcde')), [200,409,409,409,409])
        self.assertEqual(len(self.bookings()), 1)

    def test_intervals(self):
        self.assertEqual(self.request(self.add)[0], 200)
        for start, end in [(510,570),(570,630),(480,1200),(540,570)]:
            self.assertEqual(self.request(dict(self.add, start=start, end=end))[0], 409)
        for start, end in [(480,540),(600,1200)]:
            self.assertEqual(self.request(dict(self.add, start=start, end=end))[0], 200)
        b = self.bookings()[1]
        self.assertEqual(self.request(dict(b, action='edit', end=630))[0], 409)
        self.assertEqual(self.bookings()[1], b)
        if len(server.ROOMS) > 1:
            self.assertEqual(self.request(dict(self.add, room=server.ROOMS[1]['id'], name='別の人'))[0], 200)

    @unittest.skipUnless(len(server.ROOMS) >= 2, '2室以上が必要')
    def test_person_across_rooms(self):
        first = dict(self.add, name='試験　ＡＢＣ')
        second = dict(self.add, room=server.ROOMS[1]['id'], name=' 試験 abc ', title='別会議')
        self.assertEqual(self.request(first)[0], 200)
        server.initialize()
        for start, end in [(540,600),(510,570),(570,630),(480,1200),(540,570)]:
            status, body = self.request(dict(second, start=start, end=end), 'b')
            self.assertEqual(status, 409)
            self.assertIn(server.ROOMS[0]['name'], body['error'])
            self.assertIn('09:00', body['error'])
            self.assertIn('10:00', body['error'])
        self.assertEqual(self.request(dict(second, name=first['name']))[0], 409)
        self.assertEqual(len(self.bookings()), 1)
        for start, end in [(480,540),(600,630)]:
            self.assertEqual(self.request(dict(second, start=start, end=end))[0], 200)
        later = (datetime.fromisoformat(self.day) + timedelta(days=1)).date().isoformat()
        self.assertEqual(self.request(dict(second, day=later))[0], 200)
        self.assertEqual(self.request(dict(first, name='別人'))[0], 409)
        self.assertEqual(self.request(dict(second, name='別人'))[0], 200)

    @unittest.skipUnless(len(server.ROOMS) >= 2, '2室以上が必要')
    def test_person_edit_and_cancel(self):
        second = dict(self.add, room=server.ROOMS[1]['id'])
        self.assertEqual(self.request(self.add)[0], 200)
        original, = self.bookings()
        move = dict(original, action='edit', room=second['room'])
        self.assertEqual(self.request(move)[0], 200)
        self.assertEqual(self.request(dict(self.add, name='別人'), 'b')[0], 200)
        before = self.bookings()
        other = next(b for b in before if not b['mine'])
        edit = dict(other, action='edit', name=self.add['name'])
        self.assertEqual(self.request(edit, 'b')[0], 409)
        self.assertEqual(self.bookings(), before)
        self.assertEqual(self.request(dict(edit, start=600, end=660), 'b')[0], 200)
        edited, = self.bookings('b', True)
        overlap = dict(edited, action='edit', start=570)
        self.assertEqual(self.request(overlap, 'b')[0], 409)
        self.assertEqual(self.bookings('b', True), [edited])
        moved, = self.bookings(mine=True)
        self.assertEqual(self.request(dict(moved, action='cancel'))[0], 200)
        self.assertEqual(self.request(overlap, 'b')[0], 200)

    @unittest.skipUnless(len(server.ROOMS) >= 2, '2室以上が必要')
    def test_person_concurrent(self):
        barrier = threading.Barrier(2)
        def submit(i):
            data = dict(self.add, room=server.ROOMS[i]['id'])
            barrier.wait()
            return self.request(data, 'ab'[i])[0]
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(submit, [0,1])), [200,409])
        self.assertEqual(len(self.bookings()), 1)

    def test_validation(self):
        for key, value in [('room',None),('start',450),('start',541),('start',600),
                           ('end',1230),('people',0),('people',True),('day','2024-02-30'),
                           ('day','2000-01-01'),('title',' '),('name','長'*21),
                           ('people',server.ROOMS[0]['capacity']+1)]:
            self.assertEqual(self.request(dict(self.add, **{key:value}))[0], 400)
        self.assertEqual(self.request(self.add,'')[0], 403)
        self.assertFalse(self.bookings())

    def test_assets(self):
        for path in ('/', '/app.js', '/style.css'):
            self.assertEqual(self.request(path=path)[0], 200)
        for path in ('/schedule.sqlite3','/.git/config','/server.py'):
            self.assertEqual(self.request(path=path)[0], 404)


if __name__ == '__main__':
    unittest.main()
