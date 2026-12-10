import asyncio
import unittest
from twitch_reader import choose_channels,parse_line
class ReaderTests(unittest.TestCase):
 def test_limit_live_first(self):
  names=['ch'+str(i) for i in range(273)];live=set(names[150:180]);chosen=choose_channels(names,live,0)
  self.assertEqual(len(chosen),90);self.assertTrue(live.issubset(chosen))
 def test_rotation(self):
  names=['ch'+str(i) for i in range(273)];self.assertNotEqual(choose_channels(names,[],0),choose_channels(names,[],1))
 def test_live_overflow(self):
  names=['ch'+str(i) for i in range(273)];self.assertEqual(len(choose_channels(names,names,1)),90)
 def test_priority_channel_is_first_and_live_channels_stay_covered(self):
  names=['neclar1s1337']+['ch'+str(i) for i in range(100)]
  live=set(names[1:39])
  chosen=choose_channels(names,live,0,priority=['neclar1s1337'])
  self.assertEqual(chosen[0],'neclar1s1337')
  self.assertTrue(live.issubset(chosen))
  self.assertEqual(len(chosen),90)
 def test_join_ack(self):
  self.assertEqual(parse_line(':me!me@me.tmi.twitch.tv JOIN #offline'),('me!me@me.tmi.twitch.tv','JOIN',['#offline'],''))
 def test_message(self):
  self.assertEqual(parse_line('@id=1 :u!u@u PRIVMSG #abc :hello :world')[1:],('PRIVMSG',['#abc'],'hello :world'))
if __name__=='__main__':unittest.main()


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
 def reader(self):
  from twitch_reader import Reader
  from types import SimpleNamespace
  return Reader(SimpleNamespace(all_channels=['a','b']), 'test', {})
 def test_first_limit_retry_is_short_and_status_honest(self):
  from unittest.mock import patch
  r=self.reader()
  with patch('twitch_reader.time.time',return_value=1000):
   r.limit_reached('a')
   self.assertEqual(r.blocked_until,1030)
   self.assertEqual(r.status['twitch'],'waiting_limit')
   self.assertEqual(r.status['twitch_retry_at'],1030)
 def test_repeated_limit_backoff_is_bounded(self):
  from unittest.mock import patch
  r=self.reader()
  with patch('twitch_reader.time.time',return_value=1000):
   for _ in range(8):r.limit_reached('a')
   self.assertEqual(r.blocked_until,1300)
 def test_join_clears_stale_limit_notice(self):
  r=self.reader();r.limit_reached('a');r.join_confirmed('a')
  self.assertEqual(r.status['twitch'],'connected')
  self.assertEqual(r.status['twitch_channels'],1)
  self.assertEqual(r.status['twitch_joined_channels'],['a'])
  self.assertNotIn('twitch_last_notice',r.status)
  self.assertNotIn('twitch_retry_at',r.status)

 def test_join_report_exposes_channel_names_and_pending_count(self):
  r=self.reader();r.joined.add('a');r.pending.add('b');r.report()
  self.assertEqual(r.status['twitch_joined_channels'],['a'])
  self.assertEqual(r.status['twitch_pending_channels'],['b'])

 async def test_consume_preserves_irc_author_for_promo_delivery(self):
  from twitch_reader import Reader
  received=[]

  class Scanner:
   all_channels=['xal9va_ot_pozitiva']

   async def event_message(self, message):
    received.append(message)

  reader=Reader(Scanner(), 'test', {})
  task=asyncio.create_task(reader.consume())
  await reader.queue.put(('xal9va_ot_pozitiva','MD-T9TE-WZD4-AH5V','streamer'))
  await asyncio.wait_for(reader.queue.join(), 1)
  task.cancel()
  await asyncio.gather(task, return_exceptions=True)
  self.assertEqual(received[0].author.name, 'streamer')
  self.assertEqual(reader.status['twitch_message_queue_depth'], 0)
