import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest


scriptPath = Path(__file__).resolve().parents[1] / 'scripts/reminder.sh'

# Each yad call logs its arguments, then answers with the next file in $HOME/answers.
FAKE_YAD = '''#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$HOME/yad.log"
[[ "$*" == *"Reminder Error"* || "$*" == *'title I38 - Reminder '* ]] && exit 0
answer="$(ls "$HOME/answers" | head -n 1)"
[[ -z "$answer" ]] && exit 1
cat "$HOME/answers/$answer"
code="${answer##*-}"
rm "$HOME/answers/$answer"
exit "$code"
'''
FAKE_NOTIFY = '''#!/usr/bin/env bash
[[ "$1" == "--help" ]] && { [[ -e "$HOME/old-notify" ]] || echo "  -A, --action=TEXT"; exit; }
printf '%s\\n' "$*" >> "$HOME/notices"
if [[ -e "$HOME/both" ]]; then sleep 1.5; echo snooze; exit; fi
if [[ -e "$HOME/snooze" ]]; then rm "$HOME/snooze"; echo snooze; fi
'''


@unittest.skipUnless(shutil.which('remind'), 'remind is not installed')
class ReminderTests(unittest.TestCase):
    def setUp(self):
        if time.strftime('%H:%M') in ('00:00', '00:01', '23:58', '23:59'):
            self.skipTest('the fixtures use times just after and before midnight')
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        (self.home / 'bin').mkdir()
        (self.home / 'answers').mkdir()
        for name, text in (('yad', FAKE_YAD), ('notify-send', FAKE_NOTIFY),
                           ('sox', '#!/bin/sh\n'), ('xclip', '#!/bin/sh\ncat > "$HOME/clipboard"\n')):
            (self.home / 'bin' / name).write_text(text)
            (self.home / 'bin' / name).chmod(0o755)
        self.reminders = self.home / '.reminders'
        self.seen = self.home / 'state/I38/reminders-seen'
        self.environment = dict(os.environ, HOME=str(self.home), XDG_STATE_HOME=str(self.home / 'state'),
                                I38_SNOOZE_SECONDS='1', PATH='{}:{}'.format(self.home / 'bin', os.environ['PATH']))

    def run_script(self, *arguments):
        return subprocess.run([str(scriptPath)] + list(arguments), env=self.environment, timeout=20,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True).stdout.strip()

    def notices(self):
        try:
            return (self.home / 'notices').read_text().splitlines()
        except OSError:
            return []

    def use(self, button, *fields):
        """Press a button in the main window, then fill in the form it opens."""
        (self.home / 'answers/1-{}'.format(button)).write_text('')
        (self.home / 'answers/2-0').write_text('\n'.join(fields) + '\n')
        self.run_script()

    def lines(self):
        return self.reminders.read_text().splitlines()

    def test_single_reminder(self):
        self.use(0, '', '', '', '2099-01-31', '', 'Pay 50% | see [list] $(x) `y`', '9', '5', 'PM')
        self.assertEqual(self.lines(), ['REM Jan 31 2099 AT 09:05PM +5 MSG Pay 50%% | see ["["]list] $(x) `y` %2.'])
        output = subprocess.check_output(['remind', '-q', str(self.reminders), '2099-01-31'],
                                         universal_newlines=True, stderr=subprocess.DEVNULL)
        self.assertIn('Pay 50% | see [list] $(x) `y` at 9:05pm.', output)

    def test_comment_and_missing_final_newline(self):
        self.reminders.write_text('REM Jan 1 2099 MSG Old')
        self.use(0, '', '# # Mine', '', '2099-01-31', '', 'Call mum', '10', '30', 'AM')
        self.assertEqual(self.lines(), ['REM Jan 1 2099 MSG Old', '# Mine',
                                        'REM Jan 31 2099 AT 10:30AM +5 MSG Call mum %2.'])

    def test_invalid_reminders_are_refused(self):
        for date, text in (('2099-02-31', 'Text'), ('tomorrow', 'Text'), ('2020-01-01', 'Text'), ('2099-01-01', 'x')):
            with self.subTest(date):
                self.use(0, '', '', '', date, '', text, '1', '0', 'AM')
                self.assertFalse(self.reminders.exists())
        self.assertIn('already passed', (self.home / 'yad.log').read_text())

    def test_repeating_reminders(self):
        self.use(2, 'Pills', '8', '0', 'AM')
        self.use(5, 'Trash', '', 'FALSE', 'TRUE', 'FALSE', 'FALSE', 'TRUE', 'FALSE', 'FALSE', '7', '15', 'PM')
        self.use(6, '', 'Rent', '5', '9', '0', 'AM', 'FALSE')
        self.use(6, '', 'Backup', '1', '9', '0', 'AM', 'TRUE')
        self.assertEqual([line for line in self.lines() if line.startswith('REM')], [
            'REM AT 08:00AM +5 MSG Pills %2.', 'REM Mon Thu AT 07:15PM +5 MSG Trash %2.',
            'REM 5 AT 09:00AM +5 MSG Rent %2.', 'REM 1 -1 AT 09:00AM +5 MSG Backup %2.'])
        for date, expected in (('2027-02-28', ['Pills', 'Backup']), ('2027-02-01', ['Pills', 'Trash']),
                               ('2027-02-05', ['Pills', 'Rent'])):
            output = subprocess.check_output(['remind', '-q', str(self.reminders), date], universal_newlines=True)
            self.assertEqual([name for name in ('Pills', 'Trash', 'Rent', 'Backup') if name in output], expected)

    def test_delete(self):
        text = '# Keep 1\n\n# Mine\nREM Jan 1 2099 MSG First \\\nmore\nREM Jan 2 2099 MSG Same\n' \
               'REM Jan 2 2099 MSG Same\n# Last\n'
        self.reminders.write_text(text)
        for line, expected in ((3, '# Keep 1\n\nREM Jan 2 2099 MSG Same\nREM Jan 2 2099 MSG Same\n# Last\n'),
                               (3, '# Keep 1\n\nREM Jan 2 2099 MSG Same\n# Last\n')):
            self.use(4, str(line))
            self.assertEqual(self.reminders.read_text(), expected)
        # The first line has no comment before it; the comment that ends the file must stay.
        self.reminders.write_text('REM Jan 1 2099 MSG Only\n# Last\n')
        self.use(4, '0')
        self.assertEqual(self.reminders.read_text(), '# Last\n')

    def test_alerts_stay_and_have_their_own_numbers(self):
        for text in ('REPEAT daily MSG Pills at 8:00am.', 'Pills at 8:00am.', '-Call mum & <dad>'):
            self.run_script(text)
        notices = self.notices()
        self.assertEqual([notice.split(' -- ')[1] for notice in notices],
                         ['Pills at 8:00am.', 'Pills at 8:00am.', '-Call mum & <dad>'])
        self.assertTrue(all(notice.startswith('-t 0 -r ') and 'transient' not in notice for notice in notices))
        numbers = [notice.split()[3] for notice in notices]
        self.assertEqual(numbers[0], numbers[1])
        self.assertNotEqual(numbers[1], numbers[2])

    def test_url_is_copied(self):
        self.run_script('Meeting https://example.org/a?b=1. at 8:00am.')
        self.assertEqual((self.home / 'clipboard').read_text(), 'https://example.org/a?b=1')

    def test_snooze(self):
        (self.home / 'snooze').touch()
        started = time.monotonic()
        self.run_script('Pills')
        self.assertGreaterEqual(time.monotonic() - started, 1)
        self.assertEqual(len(self.notices()), 2)

    def test_snooze_after_an_early_warning_repeats_once(self):
        (self.home / 'both').touch()
        processes = []
        for _ in range(2):
            processes.append(subprocess.Popen([str(scriptPath), 'Pills'], env=self.environment))
            time.sleep(0.5)
        (self.home / 'both').unlink()
        for process in processes:
            process.wait(timeout=10)
        self.assertEqual(len(self.notices()), 3)

    def test_old_notify_send_has_no_snooze(self):
        (self.home / 'old-notify').touch()
        self.run_script('Pills')
        self.assertNotIn('snooze', self.notices()[0])

    def test_next(self):
        self.assertEqual(self.run_script('--next'), '')
        self.reminders.write_text('REM AT 12:00AM +5 MSG Early %2.\n')
        self.assertEqual(self.run_script('--next'), '')
        self.reminders.write_text('REM AT 12:00AM +5 MSG Early %2.\nREM MSG Untimed\n'
                                  'REM AT 11:59PM +5 REPEAT daily MSG Late %2.\n')
        self.assertEqual(self.run_script('--next'), 'Next reminder: Late at 11:59pm')

    def test_missed(self):
        self.reminders.write_text('REM AT 12:00AM +5 MSG Early %2.\nREM AT 11:59PM +5 MSG Late %2.\n')
        # Nothing is known about earlier today the first time.
        self.run_script('--missed')
        self.assertEqual(self.notices(), [])
        self.seen.write_text('2020-01-01 1577880000 5\n')
        self.run_script('--missed')
        self.assertEqual([notice.split(' -- ')[1] for notice in self.notices()],
                         ['Missed reminder: Early at 12:00am.'])
        # It is only announced once, and old days are dropped from the record.
        self.run_script('--missed')
        self.assertEqual(len(self.notices()), 1)
        self.assertNotIn('2020', self.seen.read_text())

    def test_alert_with_other_wording_is_not_missed(self):
        self.reminders.write_text('REM AT 12:00AM +5 MSG Early %1.\n')
        self.seen.parent.mkdir(parents=True)
        midnight = time.mktime(time.strptime(time.strftime('%Y-%m-%d'), '%Y-%m-%d'))
        self.seen.write_text('{} {:.0f} 5\n'.format(time.strftime('%Y-%m-%d'), midnight + 20))
        self.run_script('--missed')
        self.assertEqual(self.notices(), [])

    def test_delivery_does_not_hide_another_reminder_due_at_the_same_time(self):
        self.reminders.write_text('REM AT 12:00AM MSG First %2.\nREM AT 12:00AM MSG Second %2.\n')
        self.run_script('First at 12:00am.')
        recordedId = self.notices()[0].split()[3]
        midnight = time.mktime(time.strptime(time.strftime('%Y-%m-%d'), '%Y-%m-%d'))
        self.seen.write_text('{} {:.0f} {}\n'.format(time.strftime('%Y-%m-%d'), midnight + 20, recordedId))

        self.run_script('--missed')
        self.run_script('--missed')
        self.assertEqual([notice.split(' -- ')[1] for notice in self.notices()],
                         ['First at 12:00am.', 'Missed reminder: Second at 12:00am.'])

    def test_ambiguous_delivery_time_does_not_hide_missed_reminders(self):
        self.reminders.write_text('REM AT 12:00AM MSG First %1.\nREM AT 12:00AM MSG Second %1.\n')
        self.seen.parent.mkdir(parents=True)
        midnight = time.mktime(time.strptime(time.strftime('%Y-%m-%d'), '%Y-%m-%d'))
        self.seen.write_text('{} {:.0f} 5\n'.format(time.strftime('%Y-%m-%d'), midnight + 20))

        self.run_script('--missed')
        self.assertCountEqual([notice.split(' -- ')[1] for notice in self.notices()],
                              ['Missed reminder: First now.', 'Missed reminder: Second now.'])

    def test_new_daily_reminder_for_earlier_today_is_not_missed(self):
        self.use(2, 'Pills', '12', '0', 'AM')
        self.run_script('--missed')
        self.assertEqual(self.notices(), [])


if __name__ == '__main__':
    unittest.main()
