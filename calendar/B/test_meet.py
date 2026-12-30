"""Synthetic fixtures with explicit UTC expectations. No remote resources."""
import contextlib
import io
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from meet import gaps, main


def event(body, uid='one'):
    return f'BEGIN:VEVENT\nUID:{uid}\n{body}\nEND:VEVENT\n'


def calendar(body):
    return f'BEGIN:VCALENDAR\nVERSION:2.0\n{body}END:VCALENDAR\n'


ONE = 'DTSTART:20260309T100000Z\nDURATION:PT1H'
NY = 'America/New_York'
RULE = ONE + '\nRRULE:FREQ=DAILY;COUNT=3'


class CalendarTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir='.')
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def cli(self, documents, begin='2026-03-09T09:00', end='2026-03-09T12:00',
            minutes=60, extra=(), ok=True):
        args = ['--from', begin, '--to', end, '--minutes', str(minutes), '--json', *extra]
        for i, (name, content) in enumerate(documents):
            path = self.folder / f'{i}.ics'
            path.write_bytes(content if isinstance(content, bytes) else content.encode())
            args.extend(['--calendar', name, str(path)])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = main(args)
        if not ok:
            self.assertEqual(status, 2, out.getvalue())
            self.assertEqual(out.getvalue(), '')
            self.assertIn('検索中止', err.getvalue())
            self.assertNotIn('PRIVATE', err.getvalue())
            return
        self.assertEqual(status, 0, err.getvalue())
        return json.loads(out.getvalue())

    def free(self, body, tz='UTC', **options):
        result = self.cli([(tz, calendar(body))], **options)
        return [(item['start'][5:16], item['end'][5:16]) for item in result['windows']]

    def test_half_open_exact_and_overlapping(self):
        first = calendar(event(ONE) + event('DTSTART:20260309T103000Z\nDURATION:PT30M', 'two'))
        second = calendar(event('DTSTART:20260309T110000Z\nDURATION:PT1H'))
        result = self.cli([('UTC', first), ('UTC', second)])
        self.assertEqual(result['windows'], [dict(start='2026-03-09T09:00:00+00:00',
            latest_start='2026-03-09T09:00:00+00:00', end='2026-03-09T10:00:00+00:00')])
        self.assertEqual(self.free(event(ONE), minutes=61), [])

    def test_earlier_long_event_and_boundary(self):
        body = event('DTSTART:20260301T100000Z\nDURATION:P8D\nRRULE:FREQ=MONTHLY') + event(
            'DTSTART:20260309T120000Z\nDURATION:PT1H', 'later')
        self.assertEqual(self.free(body), [('03-09T10:00', '03-09T12:00')])

    def test_seconds(self):
        result = self.cli([('UTC', calendar(event(ONE.replace('100000', '100001'))))])
        self.assertEqual(result['windows'][0]['latest_start'], '2026-03-09T09:00:01+00:00')
        self.assertEqual(len(result['windows']), 1)

    def test_floating_nepal(self):
        self.assertEqual(self.free(event(ONE.replace('100000Z', '154500')), 'Asia/Kathmandu'),
                         [('03-09T09:00', '03-09T10:00'), ('03-09T11:00', '03-09T12:00')])

    def test_dst_weekly(self):
        body = event(f'DTSTART;TZID={NY}:20260302T090000\nDURATION:PT1H\nRRULE:FREQ=WEEKLY;COUNT=2')
        self.assertEqual(self.free(body, begin='2026-03-02T13:00', end='2026-03-09T15:00'),
                         [('03-02T13:00', '03-02T14:00'), ('03-02T15:00', '03-09T13:00'),
                          ('03-09T14:00', '03-09T15:00')])

    def test_gap_does_not_consume_count(self):
        body = event(f'DTSTART;TZID={NY}:20260307T023000\nDURATION:PT1H\nRRULE:FREQ=DAILY;COUNT=3')
        self.assertEqual(self.free(body, begin='2026-03-08T05:00', end='2026-03-10T09:00'),
                         [('03-08T05:00', '03-09T06:30'), ('03-09T07:30', '03-10T06:30'),
                          ('03-10T07:30', '03-10T09:00')])

    def test_fall_back_elapsed(self):
        result = self.cli([('UTC', calendar(event(ONE)))], begin='2026-11-01T05:00Z',
                          end='2026-11-01T07:00Z', minutes=90, extra=['--zone', NY])
        self.assertEqual(result['windows'], [dict(start='2026-11-01T01:00:00-04:00',
            latest_start='2026-11-01T01:30:00-04:00', end='2026-11-01T02:00:00-05:00')])

    def test_all_day_short_long_and_exclusive(self):
        for date, start, end, want in [
            ('20260308', '2026-03-08T04:00', '2026-03-09T05:00',
             [('03-08T04:00', '03-08T05:00'), ('03-09T04:00', '03-09T05:00')]),
            ('20261101', '2026-11-01T03:00', '2026-11-02T06:00',
             [('11-01T03:00', '11-01T04:00'), ('11-02T05:00', '11-02T06:00')])]:
            self.assertEqual(self.free(event('DTSTART;VALUE=DATE:' + date), NY,
                                       begin=start, end=end), want)
        body = event('DTSTART;VALUE=DATE:20260307\nDTEND;VALUE=DATE:20260309')
        self.assertEqual(self.free(body, NY, begin='2026-03-08T04:00'), [('03-09T04:00', '03-09T12:00')])

    def test_nominal_vs_exact_duration(self):
        start = f'DTSTART;TZID={NY}:20260306T120000\nRRULE:FREQ=DAILY;COUNT=2\n'
        for tail, hour in [('DURATION:P1D', '16'), ('DURATION:PT24H', '17'),
                           (f'DTEND;TZID={NY}:20260307T120000', '17')]:
            self.assertEqual(self.free(event(start + tail), begin='2026-03-08T15:00',
                                       end='2026-03-08T18:00'), [(f'03-08T{hour}:00', '03-08T18:00')])

    def test_change_cancel_exdate_rdate(self):
        body = (event('RECURRENCE-ID:20260310T100000Z\nSTATUS:CANCELLED') +
                event(RULE + '\nEXDATE:20260309T100000Z\nRDATE:20260311T090000Z,20260312T100000Z') +
                event('RECURRENCE-ID:20260311T100000Z\nDTSTART:20260309T120000Z\nDURATION:PT1H'))
        self.assertEqual(self.free(body, end='2026-03-12T12:00'),
                         [('03-09T09:00', '03-09T12:00'), ('03-09T13:00', '03-11T09:00'),
                          ('03-11T10:00', '03-12T10:00'), ('03-12T11:00', '03-12T12:00')])
        self.assertEqual(self.free(body, end='2026-03-09T14:00'),
                         [('03-09T09:00', '03-09T12:00'), ('03-09T13:00', '03-09T14:00')])

    def test_until_inclusive_and_utc_exdate(self):
        body = event(f'DTSTART;TZID={NY}:20260302T060000\nDURATION:PT1H\n'
                     'RRULE:FREQ=WEEKLY;UNTIL=20260309T100000Z\nEXDATE:20260302T110000Z')
        self.assertEqual(self.free(body, begin='2026-03-02T10:00', end='2026-03-16T12:00'),
                         [('03-02T10:00', '03-09T10:00'), ('03-09T11:00', '03-16T12:00')])

    def test_monthly_and_yearly(self):
        for rule in ('MONTHLY;BYDAY=2MO', 'YEARLY;BYMONTH=3;BYDAY=MO;BYSETPOS=2'):
            self.assertEqual(self.free(event(ONE + '\nRRULE:FREQ=' + rule)),
                             [('03-09T09:00', '03-09T10:00'), ('03-09T11:00', '03-09T12:00')])

    def test_status(self):
        body = (event(ONE + '\nTRANSP:TRANSPARENT') + event(ONE + '\nSTATUS:CANCELLED', '2')
                + event(ONE.replace('100000', '090000') + '\nSTATUS:TENTATIVE', '3'))
        self.assertEqual(self.free(body), [('03-09T10:00', '03-09T12:00')])

    def test_hours_in_two_zones(self):
        when = ['--work', 'Asia/Tokyo', '12345', '17:00', '20:00',
                '--work', NY, '1', '05:00', '08:00']
        self.assertEqual(self.free(event(ONE), extra=when), [('03-09T09:00', '03-09T10:00')])
        self.assertEqual(self.free(event(ONE), extra=['--work', 'UTC', '67', '09:00', '12:00']), [])

    def test_local_only_folding_alarm_and_quoted_params(self):
        doc = calendar(event('DTSTART;TZID="Etc/UTC":20260309T10\n 0000\nDURATION:PT1H\n'
             'ATTENDEE;CN="A:B;C":urn:example:participant\nSUMMARY:私用\n'
             'ATTACH:https://example.invalid/a\nBEGIN:VALARM\nACTION:EMAIL\nTRIGGER:-PT5M\nEND:VALARM'))
        raw = doc.replace('\n', '\r\n').encode().replace(b'\xe7\xa7', b'\xe7\r\n \xa7')
        with patch('socket.socket', side_effect=AssertionError('network')), patch(
                'socket.getaddrinfo', side_effect=AssertionError('dns')):
            result = self.cli([('UTC', raw)])
        self.assertEqual(len(result['windows']), 2)
        self.assertNotIn('example.invalid', str(result))

    def test_vtimezone_policy(self):
        doc = calendar('BEGIN:VTIMEZONE\nTZID:America/New_York\nEND:VTIMEZONE\n' + event(ONE))
        self.cli([(NY, doc)], ok=False)
        self.assertEqual(self.cli([(NY, doc)], extra=['--use-iana'])['iana_override_files'], [1])

    def test_rejection_is_atomic(self):
        good = calendar(event(ONE))
        for doc in (b'\xff', '', calendar(''), good[:-15], good + good, calendar(event(ONE) * 2),
                    calendar('BEGIN:VFREEBUSY\nEND:VFREEBUSY\n') , good.replace('UID:', 'SUMMARY:'),
                    good.replace('DTSTART:', 'DTSTART;TZID=PRIVATE:').replace('0000Z','0000'),
                    good.replace('VERSION:2.0', 'VERSION:2.0\nMETHOD:REQUEST')):
            with self.subTest(doc=doc):
                self.cli([('UTC', good), ('UTC', doc)], ok=False)

    def test_rejected_events(self):
        for body in ('DTSTART:20260309T100000Z', ONE + '\nDTEND:20260309T110000Z',
                     ONE.replace('PT1H', 'PT0M'), ONE.replace('20260309', '20260230'),
                     ONE.replace('DTSTART', 'DTSTART;TZID=UTC'), ONE + '\nSTATUS:PRIVATE',
                     ONE + '\nRECURRENCE-ID:20260309T090000Z',
                     RULE + '\nRDATE;VALUE=PERIOD:20260309T090000Z/PT1H',
                     RULE + '\nRECURRENCE-ID;RANGE=THISANDFUTURE:20260309T090000Z',
                     'DTSTART:20260309T110000Z\nDTEND:20260309T100000Z',
                     f'DTSTART;TZID={NY}:20261101T013000\nDURATION:PT1H',
                     f'DTSTART;TZID={NY}:20260308T023000\nDURATION:PT1H'):
            with self.subTest(body=body):
                self.cli([('UTC', calendar(event(body)))], ok=False)

    def test_misspelled_recurrence_fails_closed(self):
        bad = ONE.replace('20260309', '20260308') + '\nRRUL:FREQ=DAILY;COUNT=3'
        self.cli([('UTC', calendar(event(bad)))], ok=False)
        self.assertEqual(self.free(event(bad.replace('RRUL:', 'RRULE:') +
                                         '\nX-APPLE-TRAVEL-ADVISORY-BEHAVIOR:AUTOMATIC')),
                         [('03-09T09:00', '03-09T10:00'), ('03-09T11:00', '03-09T12:00')])

    def test_missing_month_day_does_not_consume_count(self):
        body = event('DTSTART:20260131T100000Z\nDURATION:PT1H\nRRULE:FREQ=MONTHLY;COUNT=2')
        self.assertEqual(self.free(body, begin='2026-03-31T09:00', end='2026-03-31T12:00'),
                         [('03-31T09:00', '03-31T10:00'), ('03-31T11:00', '03-31T12:00')])

    def test_conflicting_changes_fail_closed(self):
        cancel = event('RECURRENCE-ID:20260309T100000Z\nSTATUS:CANCELLED')
        moved = event('RECURRENCE-ID:20260309T100000Z\n' + ONE.replace('100000', '120000'))
        self.cli([('UTC', calendar(event(RULE) + cancel + moved))], ok=False)

    def test_all_day_exception_and_extra(self):
        body = event('DTSTART;VALUE=DATE:20260308\nRRULE:FREQ=DAILY;COUNT=2\n'
                     'EXDATE;VALUE=DATE:20260309\nRDATE;VALUE=DATE:20260310')
        self.assertEqual(self.free(body, 'Asia/Tokyo', begin='2026-03-08T14:00', end='2026-03-10T16:00'),
                         [('03-08T15:00', '03-09T15:00'), ('03-10T15:00', '03-10T16:00')])

    def test_rejected_rules(self):
        for rule in ('SECONDLY', 'DAILY;COUNT=0', 'DAILY;COUNT=4;UNTIL=20260309T100000Z',
                     'WEEKLY;BYDAY=TU', 'MONTHLY;BYDAY=2MO,TU', 'DAILY;BYHOUR=10',
                     'DAILY;INTERVAL=0', 'DAILY;UNTIL=20260310T100000', 'WEEKLY;BYMONTHDAY=2'):
            with self.subTest(rule=rule):
                self.cli([('UTC', calendar(event(ONE + '\nRRULE:FREQ=' + rule)))], ok=False)

    def test_rejected_search(self):
        for options in [dict(begin='2026-03-09T12:00'), dict(minutes=0), dict(end='2028-03-09T12:00'),
                        dict(extra=['--zone', NY], begin='2026-03-08T02:15'),
                        dict(extra=['--work', NY, '1', '18:00', '07:00'])]:
            self.cli([('UTC', calendar(event(ONE)))], ok=False, **options)

    def test_cli_example(self):
        cmd = [sys.executable, '-B', 'meet.py', '--calendar', 'Asia/Tokyo', 'examples/tokyo.ics',
               '--calendar', NY, 'examples/new-york.ics', '--zone', 'Asia/Tokyo',
               '--from', '2026-03-09T21:00', '--to', '2026-03-10T00:00', '--minutes', '45', '--json']
        data = json.loads(subprocess.check_output(cmd))
        self.assertEqual([w['latest_start'] for w in data['windows']],
                         ['2026-03-09T21:15:00+09:00', '2026-03-09T23:15:00+09:00'])

    def test_against_minute_oracle(self):
        rng = random.Random(278)
        for _ in range(300):
            blocks = [(a, a + rng.randrange(1, 61 - a))
                      for a in (rng.randrange(60) for _ in range(rng.randrange(15)))]
            size = rng.randrange(1, 21)
            expected = {m for m in range(61 - size) if all(
                m + size <= a or m >= b for a, b in blocks)}
            actual = {m for a, b in gaps(blocks, 0, 60, size) for m in range(a, b - size + 1)}
            self.assertEqual(actual, expected)


if __name__ == '__main__':
    unittest.main()
