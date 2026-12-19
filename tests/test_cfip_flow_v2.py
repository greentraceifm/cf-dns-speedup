import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cfip_flow_v2 as flow


class Flow(unittest.TestCase):
    def setUp(self):
        self.edge = ("127.0.0.2", 24443)
        self.binding = flow.Binding("task", "lab", "abc", (501, 1000),
                                    (("127.0.0.1", 4000), ("127.0.0.1", 29080)),
                                    (("127.0.0.1", 5000), self.edge))
        self.listeners = frozenset({self.binding.ingress[1]})
        self.first = flow.Frame(10, (501, 1000), flow.Socket(7, 31, 66000, 200),
                                flow.Socket(8, 32, 500, 72000), 3, self.binding)
        self.last = flow.Frame(20, (501, 1000), flow.Socket(7, 31, 20972000, 200),
                               flow.Socket(8, 32, 1100, 21024000), 89, self.binding)

    def verify(self, **changes):
        data = dict(start=self.binding, end=self.binding, frames=[self.first, self.last], peer=self.edge,
                    http=200, received=flow.BODY, digest="a"*64, expected="a"*64)
        return flow.verify(**dict(data, **changes))

    def test_other_connections_are_diagnostic_only(self):
        proof = self.verify()
        self.assertEqual((proof["schema"], proof["opens_delta"]), ("cfip.flow.v2", 86))
        self.assertFalse(proof["apply"])
        self.assertFalse(proof["global_quiet"])
        self.assertEqual(proof["production_samples"], 0)
        self.assertNotIn("127.", str(proof))

    def test_held_body_requires_complete_progress_before_close(self):
        before = replace(self.first, stamp=1, ingress=replace(self.first.ingress, acked=100),
                         dial=replace(self.first.dial, received=200))
        data = dict(before=before, block=self.first, held=self.last, peer=self.edge,
                    http=200, received=flow.BODY, digest="b"*64, expected="b"*64)
        proof = flow.verify_live_body(**data)
        self.assertEqual((proof["status"], proof["frames"], proof["production_samples"]), ("LAB_ONLY", 3, 0))
        for bad in (dict(received=flow.BODY-1), dict(http=204), dict(digest="c"*64),
                    dict(block=replace(self.first, dial=self.last.dial)),
                    dict(held=replace(self.last, ingress=replace(self.last.ingress, acked=flow.BODY+99))),
                    dict(held=replace(self.last, dial=replace(self.last.dial, received=flow.BODY+199))),
                    dict(held=replace(self.last, dial=replace(self.last.dial, cookie=99))),
                    dict(held=replace(self.last, generation=(501, 1001)))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                flow.verify_live_body(**dict(data, **bad))

    @patch.object(flow.time, "sleep")
    def test_held_pair_only_waits_for_ack_and_keeps_every_frame(self, sleep):
        before = replace(self.first, stamp=1, ingress=replace(self.first.ingress, acked=100),
                         dial=replace(self.first.dial, received=200))
        slow = replace(self.last, stamp=18, ingress=replace(self.last.ingress, acked=flow.BODY+99))
        other = replace(self.binding, task="other", session="other",
                        ingress=(("127.0.0.1", 4001), self.binding.ingress[1]),
                        dial=(("127.0.0.1", 5001), self.edge))

        def second(frame):
            return replace(frame, binding=other, ingress=replace(frame.ingress, inode=9, cookie=33),
                           dial=replace(frame.dial, inode=10, cookie=34))

        def check(read, **changes):
            receipt = dict(http=200, received=flow.BODY, digest="b"*64)
            return flow.held_pair([before, second(before)], [self.first, second(self.first)], read,
                                  self.edge, {0: receipt, 1: dict(receipt, **changes)}, "b"*64)

        first = [slow, second(replace(self.last, stamp=18))]
        final = [self.last, second(self.last)]
        read = Mock(side_effect=[first, final])
        held, proofs = check(read)
        self.assertEqual(held, final)
        self.assertEqual([p["frames"] for p in proofs], [4, 4])
        self.assertEqual(read.call_count, 2)
        sleep.assert_called_once()
        for bad in (replace(self.last, ingress=replace(slow.ingress, acked=flow.BODY+98)),
                    replace(self.last, dial=replace(slow.dial, cookie=55)),
                    replace(self.last, generation=(501, 1001)), replace(self.last, stamp=18)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check(Mock(side_effect=[first, [bad, final[1]]]))
        for bad, reason in ((second(replace(slow, dial=replace(slow.dial, received=flow.BODY))), "incomplete_live_dial"),
                            (slow, "attribution_unavailable")):
            read = Mock(return_value=[slow, bad])
            with self.assertRaisesRegex(ValueError, reason):
                check(read)
            read.assert_called_once()
        with self.assertRaisesRegex(ValueError, "incomplete_body"):
            check(Mock(return_value=first), http=204)
        with self.assertRaisesRegex(ValueError, "socket_unavailable"):
            check(Mock(side_effect=[first, ValueError("socket_unavailable")]))
        with patch.object(flow.time, "monotonic", side_effect=[0, .1, 1]):
            read = Mock(return_value=first)
            with self.assertRaisesRegex(ValueError, "held_ack_timeout"):
                check(read)
            read.assert_called_once()
        with patch.object(flow.time, "monotonic", side_effect=[0, 1.1]):
            with self.assertRaisesRegex(ValueError, "held_capture_timeout"):
                check(Mock(return_value=final))

    def test_receiver_tracks_two_distinct_live_streams_through_finish(self):
        target = ("127.0.0.1", 24444)
        source = "192.0.2.1"
        streams = {}
        for i in (1, 2):
            key = str(i)*32
            binding = replace(self.binding, session=key, ingress=((source, 4000+i), self.edge),
                              dial=(("127.0.0.1", 5000+i), target))
            streams[key] = [flow.Frame(n, binding.generation, flow.Socket(i, i+10, n, n),
                                       flow.Socket(i+2, i+20, n, n), 4, binding)
                            for n in (1, 65536, flow.BODY+1)]

        def check(rows):
            flow.verify_peer_pair(rows, source, self.edge, target)

        check(streams)
        (a, first), (b, second) = streams.items()
        end = second[-1]
        for bad in (first, second[:2], second[::-1],
                    [replace(f, binding=replace(f.binding, ingress=first[0].binding.ingress)) for f in second],
                    [replace(f, binding=replace(f.binding, dial=(f.binding.dial[0], self.edge))) for f in second],
                    [replace(f, dial=replace(f.dial, cookie=first[0].dial.cookie)) for f in second],
                    [*second[:2], replace(end, ingress=replace(end.ingress, received=65536))],
                    [*second[:2], replace(end, dial=replace(end.dial, received=flow.BODY))],
                    [*second[:2], replace(end, dial=replace(end.dial, inode=888))],
                    [*second[:2], replace(end, generation=(501, 1001))]):
            with self.assertRaises(ValueError):
                check({a: first, b: bad})
        with self.assertRaises(ValueError):
            check({a: first})

    def test_peer_order_and_rejection(self):
        first = self.binding.ingress
        second = (("127.0.0.1", 4001), first[1])
        tasks = {first: "a", second: "b"}
        addresses = [("192.0.2.1", port) for port in (5001, 5002)]
        owned = {first[::-1], second[::-1], *((a, self.edge) for a in addresses)}
        one = first, ["a"*32], ["192.0.2.1:5002"]
        two = second, ["b"*32], ["192.0.2.1:5001"]

        def bind(rows, sockets=owned):
            return flow.peer_bindings(rows, tasks, "lab", (100, 10), "192.0.2.1", self.edge, sockets)

        result = bind([two, one])
        self.assertEqual(result, bind([one, two]))
        self.assertEqual(result[first].dial, (addresses[1], self.edge))
        self.assertEqual(result[second].session, two[1][0])
        for bad in ([], [one], [one, one], [one, two, two], [one, (second, one[1], two[2])],
                    [one, (second, two[1], one[2])], [one, (second, two[1], [])],
                    [one, (second, [], two[2])], [one, (second, two[1]*2, two[2])],
                    [one, (second, two[1], two[2]*2)], [one, (second, two[1], ["192.0.2.3:5001"])],
                    [one, (second, two[1], ["192.0.2.1:65536"])]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bind(bad)
        with self.assertRaises(ValueError):
            bind([one, two], owned - {second[::-1]})
        with self.assertRaises(ValueError):
            bind([one, two], owned | {(addresses[0], ("127.0.0.2", 1234))})

    def test_link_counts_require_progress_and_clean_controls(self):
        start, block, end = (1, 0, 0, 0), (2, 1, 0, 0), (2, 7, 0, 0)
        flow.verify_link_counts([start, block, end])
        for invalid in [(start, end), (start, start, end), (start, block, block), (start, block, start),
                        (start, block, (3, 7, 0, 1)), (start, (2, 1, 1, 0), end),
                        (start, block, (3, 7, False, 0)), (start, block, (3, 100001, 0, 0)),
                        (start, block, (3, 7)), (start, (1, 1, 0, 0), end)]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                flow.verify_link_counts(list(invalid))

    def test_background_traffic_cannot_advance_paused_target(self):
        start = (1, 2, 0, 0)
        flow.verify_paused_link(start, start)
        for row in [(2, 2, 0, 0), (1, 3, 0, 0), (0, 2, 0, 0), (True, 2, 0, 0),
                    (1, 2, 1, 0), (1, 2, 0, 1), (1, 2, 0), (1, 100001, 0, 0)]:
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "paused_link_changed"):
                flow.verify_paused_link(start, row)
            with self.assertRaises(ValueError):
                flow.verify_paused_link(row, start)

    def test_device_evidence_is_scoped_to_the_bound_socket_and_window(self):
        start = flow.DeviceSample(self.binding, 32, 7, 12, 80, 50, 0, 0)
        block = replace(start, stamp=21, sent=180, received=66000)
        end = replace(block, stamp=25, sent=1200, received=50+flow.BODY)

        def check(rows=(start, block, end), last=self.last):
            flow.verify_device(self.first, last, list(rows), 7)

        check()
        for changes in (dict(cookie=31), dict(ifindex=1), dict(wrong_device=12),
                        dict(wrong_port=1), dict(wrong_port=False), dict(stamp=19),
                        dict(binding=replace(self.binding, task="other")), dict(received=50),
                        dict(sent=80), dict(received=2**64), dict(sent=200.0)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                check((start, replace(block, **changes), end))
        for part in ((), (start, block), (start, block, replace(end, received=49+flow.BODY)),
                     (start, block, replace(end, sent=179)), (replace(start, stamp=10), block, end)):
            with self.assertRaises(ValueError):
                check(part)
        with self.assertRaises(ValueError):
            check(last=replace(self.last, dial=replace(self.last.dial, cookie=77)))

    def test_refuse_changed_binding_or_response(self):
        for change in (dict(session="other"), dict(session=""), dict(environment="changed"),
                       dict(task="B"), dict(generation=(501, 1111)), dict(dial=self.binding.ingress)):
            with self.assertRaises(ValueError):
                self.verify(end=replace(self.binding, **change))
        for invalid in (dict(peer=("127.0.0.3", 24443)), dict(http=204), dict(received=100),
                        dict(digest="b"*64), dict(digest="z"*64, expected="z"*64),
                        dict(received=float(flow.BODY)), dict(frames=[self.first]),
                        dict(frames=[self.first, replace(self.last, binding=replace(self.binding, task="other"))])):
            with self.assertRaises(ValueError):
                self.verify(**invalid)

    def test_reuse_process_restart_and_missing_counters(self):
        for change in (dict(generation=(501, 2000)), dict(stamp=10), dict(opens=1),
                       dict(dial=replace(self.last.dial, inode=9)),
                       dict(dial=replace(self.last.dial, cookie=55)),
                       dict(dial=replace(self.last.dial, received=72000)),
                       dict(ingress=replace(self.last.ingress, received=100)),
                       dict(ingress=replace(self.last.ingress, acked=66000)),
                       dict(ingress=replace(self.last.ingress, cookie=0))):
            with self.assertRaises(ValueError):
                self.verify(frames=[self.first, replace(self.last, **change)])

    def test_private_dial_refuses_shared_or_wrong_peer(self):
        inbound = self.binding.ingress[::-1]
        sockets = {inbound, self.binding.dial}
        self.assertEqual(flow.private_dial(self.binding.ingress, self.edge, sockets), self.binding.dial)
        for snapshot in ({inbound}, sockets | {(("127.0.0.1", 5001), self.edge)},
                         {inbound, (self.binding.dial[0], ("127.0.0.3", 24443))}):
            with self.assertRaises(ValueError):
                flow.private_dial(self.binding.ingress, self.edge, snapshot)

    def test_post_binding_open_requires_both_independent_ends(self):
        inbound = self.binding.ingress[::-1]
        dial = self.binding.dial
        before = flow.Ambient(self.binding.generation, (3, 2), {inbound: self.first.ingress, dial: self.first.dial},
                              self.listeners)
        after = replace(before, opens=(4, 3), sockets={inbound: self.last.ingress, dial: self.last.dial})
        conn = (("127.0.0.1", 5101), ("127.0.0.1", 5102))
        client, server = flow.Socket(10, 61, 0, 0), flow.Socket(11, 62, 0, 0)
        pair = {conn: client, conn[::-1]: server}
        prior = {self.binding.ingress}
        current = prior | set(pair)
        flow.verify_local_open(self.first, before, after, pair, prior, current)
        for old, new in ((current, current), (prior, set(pair)), (prior, current | {dial})):
            with self.assertRaisesRegex(ValueError, "local_pair"):
                flow.verify_local_open(self.first, before, after, pair, old, new)
        for bad in ({}, {conn: client}, {conn: client, inbound: server}, {dial: client, dial[::-1]: server},
                    {inbound: client, inbound[::-1]: server}, {conn: client, conn[::-1]: replace(server, cookie=32)},
                    {conn: client, conn[::-1]: replace(server, inode=10)}):
            with self.assertRaises(ValueError):
                flow.verify_local_open(self.first, before, after, bad, prior, prior | set(bad))
        for mutation in (dict(generation=(501, 1001)), dict(listeners=frozenset()), dict(opens=(5, 4)), dict(opens=(4, 2)),
                         dict(opens=(4, 3.0)), dict(sockets={inbound: self.first.ingress}),
                         dict(sockets={**after.sockets, conn: client}),
                         dict(sockets={**after.sockets, dial: replace(self.last.dial, cookie=45)}),
                         dict(sockets={**after.sockets, dial: replace(self.last.dial, received=1)})):
            with self.assertRaises(ValueError):
                flow.verify_local_open(self.first, before, replace(after, **mutation), pair, prior, current)

    def test_socks_stage_requires_one_new_accept_then_one_new_dial(self):
        inbound, dial = self.binding.ingress[::-1], self.binding.dial
        old = {(inbound[0], ("127.0.0.1", 4002)): flow.Socket(10, 55, 20, 40),
               (("127.0.0.1", 5002), self.edge): flow.Socket(11, 56, 10, 50)}
        base = flow.Ambient(self.first.generation, (4, 2), old, self.listeners)
        initial = replace(self.first.ingress, acked=2, received=3)
        accept = replace(base, opens=(5, 3), sockets={**old, inbound: initial})
        ready = replace(base, opens=(6, 3), sockets={**old, inbound: self.first.ingress,
                                                   dial: self.first.dial})
        caller = flow.Socket(13, 60, 3, 2)
        end = replace(caller, acked=200, received=66000)

        def check(stage=accept, now=ready, start=caller, last=end, inode=caller.inode):
            return flow.verify_socks_stage(base, stage, now, self.binding.ingress, self.edge, start, last,
                                           request_inode=inode)

        self.assertEqual(check(), dial)
        with self.assertRaisesRegex(ValueError, "caller_identity"):
            check(start=replace(caller, inode=19, cookie=69), last=replace(end, inode=19, cookie=69))
        with self.assertRaisesRegex(ValueError, "caller_identity"):
            check(inode=float(caller.inode))
        for stage in (base, ready, replace(accept, generation=(501, 1001)), replace(accept, opens=(6, 4)),
                      replace(accept, listeners=frozenset()),
                      replace(accept, sockets=ready.sockets), replace(accept, sockets={inbound: initial})):
            with self.assertRaises(ValueError):
                check(stage)
        for change in (dict(acked=True), dict(received=0), dict(inode=0), dict(cookie=32),
                       dict(acked=end.acked), dict(received=end.received)):
            with self.assertRaises(ValueError):
                check(start=replace(caller, **change))
        for conn, sock in accept.sockets.items():
            for change in (dict(cookie=999), dict(inode=22), dict(received=2**63)):
                with self.assertRaises(ValueError):
                    check(replace(accept, sockets={**accept.sockets, conn: replace(sock, **change)}))
        for change in (dict(cookie=77), dict(inode=10), dict(acked=3), dict(received=2)):
            with self.assertRaises(ValueError):
                check(last=replace(end, **change))
        for now in (accept, replace(ready, opens=(7, 4)), replace(ready, sockets={**old, dial: self.first.dial})):
            with self.assertRaises(ValueError):
                check(now=now)

    def test_three_inbounds_require_stable_listeners_and_one_unambiguous_new_dial(self):
        local = "127.0.0.1"
        a, b = (local, 29081), (local, 29082)
        listeners = self.listeners | {a, b}
        old = {(a, (local, 4021)): flow.Socket(10, 40, 20, 4),
               (b, (local, 4022)): flow.Socket(11, 41, 20, 4),
               ((local, 5021), self.edge): flow.Socket(12, 42, 4, 20),
               ((local, 5022), self.edge): flow.Socket(13, 43, 4, 20)}
        before = flow.Ambient(self.first.generation, (4, 2), old, listeners)
        ready = replace(before, opens=(6, 3), sockets={
            **old, self.binding.ingress[::-1]: self.first.ingress, self.binding.dial: self.first.dial})

        def check(base=before, now=ready):
            return flow.ambient_dial(base, now, self.binding.ingress, self.edge)

        self.assertEqual(check(), self.binding.dial)
        for invalid in (frozenset(), self.listeners, listeners - self.listeners, listeners - {a},
                        listeners | {("0.0.0.0", 9999)}, listeners | {self.binding.dial[0]},
                        listeners | {self.binding.ingress[0]}, listeners | {(local, True)}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                check(replace(before, listeners=invalid), replace(ready, listeners=invalid))
        with self.assertRaisesRegex(ValueError, "listener_scope"):
            check(now=replace(ready, listeners=listeners | {(local, 29083)}))
        for unexpected in ((a, (local, 4200)), ((local, 5044), self.edge)):
            with self.assertRaises(ValueError):
                check(now=replace(ready, sockets={**ready.sockets, unexpected: flow.Socket(14, 44, 0, 0)}))

    def test_redirected_background_requires_both_original_callers(self):
        local = "127.0.0.1"
        socks = self.binding.ingress[1]
        redirect, origin = (local, 21071), (local, 24444)
        a, b = (local, 4101), (local, 4102)
        sockets = {(socks, a): self.first.ingress, (redirect, b): flow.Socket(10, 40, 20, 4),
                   ((local, 5021), self.edge): flow.Socket(12, 42, 4, 20),
                   ((local, 5022), self.edge): flow.Socket(13, 43, 4, 20)}
        prior = flow.Ambient(self.first.generation, (4, 2), sockets, self.listeners | {redirect})
        owned = {(a, socks), (b, origin)}

        def check(observed=owned, mapping=(24444, 21071), sample=prior):
            return flow.background_callers(sample, observed, [socks[1], origin[1]], mapping)

        self.assertEqual(check(), owned)
        for incorrect in (set(), {(a, socks)}, {(a, socks), (b, redirect)}, {(b, socks), (a, origin)}):
            with self.assertRaises(ValueError):
                check(observed=incorrect)
        for wrong in (None, (21071, 24444), (24444, socks[1]), (24444, 21072)):
            with self.assertRaises(ValueError):
                check(mapping=wrong)
        with self.assertRaises(ValueError):
            check(sample=replace(prior, listeners=prior.listeners | {origin}))
        with self.assertRaises(ValueError):
            check(sample=replace(prior, sockets={**sockets, self.binding.dial: self.first.dial}))

    def test_unpaired_background_does_not_bind_by_byte_count(self):
        inbound = self.binding.ingress[::-1]
        dial = self.binding.dial
        entry = (inbound[0], ("127.0.0.1", 4002))
        exit_ = (("127.0.0.1", 5002), self.edge)
        old = {entry: flow.Socket(10, 55, 20, 40), exit_: flow.Socket(11, 56, 10, 50)}
        base = flow.Ambient(self.first.generation, (4, 2), old, self.listeners)
        sockets = {entry: replace(old[entry], acked=flow.BODY),
                   exit_: replace(old[exit_], received=flow.BODY),
                   inbound: self.first.ingress, dial: self.first.dial}
        current = replace(base, sockets=sockets, opens=(6, 3))

        def check(now=current):
            return flow.ambient_dial(base, now, self.binding.ingress, self.edge)

        self.assertEqual(check(), dial)
        for mutation in (dict(generation=(501, 1001)), dict(opens=(7, 4)), dict(opens=(6, 4)),
                         dict(opens=(5, 3)), dict(opens=(6, 3.0)),
                         dict(sockets={**sockets, (("127.0.0.1", 5003), self.edge): flow.Socket(13, 99, 0, 0)})):
            with self.assertRaises(ValueError):
                check(replace(current, **mutation))
        for conn in sockets:
            with self.assertRaises(ValueError):
                check(replace(current, sockets={k: v for k, v in sockets.items() if k != conn}))
        for mutation in (dict(inode=12), dict(cookie=57), dict(cookie=0), dict(received=49),
                         dict(inode=self.first.dial.inode), dict(acked=-1)):
            with self.assertRaises(ValueError):
                check(replace(current, sockets={**sockets, exit_: replace(old[exit_], **mutation)}))
        with self.assertRaises(ValueError):
            check(replace(current, sockets={**sockets, dial: replace(self.first.dial, cookie=55)}))

    @patch.object(flow.subprocess, "run")
    def test_exact_mark_required_in_same_reply(self, run):
        for bad in (False, True, 0, -1, 2**32, "17", 17.0):
            with self.assertRaisesRegex(ValueError, "invalid_mark"):
                flow.lookup(self.binding.dial, required_mark=bad)
        run.assert_not_called()
        result = run.return_value
        result.stdout = b"8 32 500 72000\n"
        for code, reason in ((8, "mark_unavailable"), (9, "mark_mismatch"), (4, "socket_unavailable")):
            result.returncode = code
            with self.assertRaisesRegex(ValueError, reason):
                flow.lookup(self.binding.dial, required_mark=17)
        result.returncode = 0
        self.assertEqual(flow.lookup(self.binding.dial, required_mark=17), self.first.dial)
        self.assertEqual(run.call_args.args[0][-1], "17")
        self.assertEqual(flow.lookup(self.binding.dial), self.first.dial)
        self.assertEqual(len(run.call_args.args[0]), 5)
        result.stdout += b"8 32 500 72000\n"
        with self.assertRaisesRegex(ValueError, "socket_unavailable"):
            flow.lookup(self.binding.dial, required_mark=17)

    def test_shared_window_requires_exact_open_accounting(self):
        flows = frozenset({("7", *self.binding.ingress[::-1]), ("8", *self.binding.dial)})
        flow.shared_checkpoint(self.first, (3, 2), (3, 2), flows)
        caller = (("127.0.0.1", 6000), self.binding.ingress[1])
        accepted = flow.Socket(9, 33, 2, 3)
        active = flows | {("9", *caller[::-1])}
        step = replace(self.last, opens=4)
        flow.shared_checkpoint(step, (3, 2), (4, 3), active, (caller, accepted))
        for counts, held in (((4, 3), flows), ((4, 4), active), ((5, 4), active),
                             ((4, 3), active | {("10", ("127.0.0.1", 5002), self.edge)})):
            with self.assertRaises(ValueError):
                flow.shared_checkpoint(replace(step, opens=counts[0]), (3, 2), counts, held, (caller, accepted))
        for wrong in (replace(accepted, inode=7), replace(accepted, cookie=32), replace(accepted, cookie=0)):
            with self.assertRaises(ValueError):
                flow.shared_checkpoint(step, (3, 2), (4, 3), active, (caller, wrong))
        with self.assertRaises(ValueError):
            flow.shared_checkpoint(step, (3, 2), (4, 3), active)

    def test_marked_shared_requires_ordered_independent_handshakes(self):
        other = replace(self.binding, task="second", session="other",
                        ingress=(("127.0.0.1", 4001), self.binding.ingress[1]),
                        dial=(("127.0.0.1", 5001), self.edge))
        second = replace(self.first, binding=other, opens=5, stamp=15,
                         ingress=flow.Socket(11, 35, 3000, 200), dial=flow.Socket(12, 36, 500, 4000))
        old = replace(self.last, opens=5)
        new = replace(second, stamp=21)
        held = frozenset({("7", *self.binding.ingress[::-1]), ("8", *self.binding.dial),
                          ("11", *other.ingress[::-1]), ("12", *other.dial)})

        def check(initial=self.first, pre=second, prior=old, current=new, counts=(5, 4), sockets=held):
            flow.marked_checkpoint((1, 2), counts, sockets, [initial, pre], [prior, current])

        check()
        for bad in (dict(initial=replace(self.first, opens=5)), dict(counts=(6, 5)),
                    dict(counts=(5, 5)), dict(pre=replace(second, stamp=10)),
                    dict(sockets=held - {("8", *self.binding.dial)}),
                    dict(sockets=held | {("13", ("127.0.0.1", 5002), self.edge)}),
                    dict(prior=replace(old, dial=replace(old.dial, cookie=81))),
                    dict(current=replace(new, generation=(501, 1001))),
                    dict(current=replace(new, dial=replace(new.dial, received=100))),
                    dict(current=replace(new, binding=self.binding))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check(**bad)
        for change in (dict(session=self.binding.session), dict(task=self.binding.task),
                       dict(environment="different"), dict(dial=self.binding.dial)):
            modified = replace(other, **change)
            with self.assertRaises(ValueError):
                check(pre=replace(second, binding=modified), current=replace(new, binding=modified))
        with self.assertRaises(ValueError):
            flow.marked_checkpoint((1, 2), (5, 4), held, [self.first, second], [new])

    def test_preflight_after_rejection_keeps_original_opens_and_background(self):
        rows = {(("127.0.0.1", 4000+i), self.edge): flow.Socket(111+i, 211+i, 10, 20)
                for i in range(4)}
        before = flow.Ambient(self.binding.generation, (20, 15), rows, self.listeners)
        after = replace(before, opens=(23, 17))
        flow.verify_rejected_close(before, after)
        for change in (dict(generation=(501, 1001)), dict(listeners=frozenset()), dict(opens=(24, 17)),
                       dict(opens=(23, 18)), dict(opens=(23, 17.0)), dict(sockets={})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                flow.verify_rejected_close(before, replace(after, **change))
        conn = next(iter(rows))
        for change in (dict(inode=311), dict(cookie=311), dict(acked=9), dict(received=19)):
            current = {**rows, conn: replace(rows[conn], **change)}
            with self.subTest(change=change), self.assertRaises(ValueError):
                flow.verify_rejected_close(before, replace(after, sockets=current))

    def test_known_close_cannot_explain_an_unknown_missing_pair(self):
        b = replace(self.binding, task="target", session="second",
                    ingress=(("127.0.0.1", 4001), self.binding.ingress[1]),
                    dial=(("127.0.0.1", 5001), self.edge))
        second = replace(self.first, binding=b, opens=5, stamp=15,
                         ingress=flow.Socket(11, 35, 3000, 200), dial=flow.Socket(12, 36, 500, 4000))
        old, target = replace(self.last, opens=5), replace(second, stamp=21)
        next_frame = replace(target, stamp=23)
        retired = frozenset({("7", *self.binding.ingress[::-1]), ("8", *self.binding.dial)})
        remaining = frozenset({("11", *b.ingress[::-1]), ("12", *b.dial)})
        args = dict(baseline=(1, 2), first=[self.first, second], overlap=[old, target],
                    prior=retired | remaining, completed=self.binding, current=(5, 4),
                    held=remaining, callers={b.ingress}, survivor=next_frame, completed_at=22)
        flow.marked_retirement(**args)
        after = replace(target, stamp=24, ingress=replace(target.ingress, acked=4000),
                        dial=replace(target.dial, received=4500))
        flow.marked_retirement(**dict(args, prior_survivor=next_frame, survivor=after))
        for stopped in (replace(after, ingress=target.ingress), replace(after, dial=target.dial),
                        replace(target, stamp=24)):
            with self.subTest(stopped=stopped), self.assertRaisesRegex(ValueError, "no_survivor_progress"):
                flow.marked_retirement(**dict(args, prior_survivor=next_frame, survivor=stopped))
        # The original strict check must still reject an unexplained loss.
        with self.assertRaisesRegex(ValueError, "unaccounted_activity"):
            flow.marked_checkpoint((1, 2), (5, 4), remaining, args["first"], args["overlap"])
        for change in (dict(first=[second]), dict(overlap=[old]), dict(prior=remaining),
                       dict(completed_at=None), dict(completed_at=21), dict(completed_at=23),
                       dict(completed_at=22.0), dict(prior_survivor=next_frame),
                       dict(prior_survivor=replace(next_frame, dial=replace(next_frame.dial, received=4600)),
                            survivor=after),
                       dict(overlap=[replace(old, stamp=21), target]),
                       dict(overlap=[replace(old, stamp=20.0), target]),
                       dict(overlap=[old, replace(target, ingress=replace(target.ingress, received=200.0))]),
                       dict(completed=b), dict(completed=replace(self.binding, task="unknown")),
                       dict(held=retired), dict(held=remaining | retired), dict(held=frozenset()),
                       dict(held=remaining | {("8", *self.binding.dial)}),
                       dict(held=remaining | {("19", ("127.0.0.1", 5002), self.edge)}),
                       dict(callers=set()), dict(callers={self.binding.ingress, b.ingress}),
                       dict(current=(6, 5)), dict(current=(5, 5)), dict(current=(5, 4.0))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                flow.marked_retirement(**dict(args, **change))
        for change in (dict(generation=(501, 1001)), dict(binding=self.binding), dict(stamp=21),
                       dict(opens=6), dict(opens=5.0), dict(dial=replace(target.dial, cookie=40)),
                       dict(ingress=replace(target.ingress, inode=7)),
                       dict(ingress=replace(target.ingress, acked=2)),
                       dict(dial=replace(target.dial, received=2)),
                       dict(dial=replace(target.dial, received=2**64))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                flow.marked_retirement(**dict(args, survivor=replace(next_frame, **change)))


if __name__ == "__main__":
    unittest.main()
