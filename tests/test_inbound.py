from __future__ import annotations

import threading
import time

from agent.inbound import ChatLocks, MessageDeduper


def test_message_deduper_keeps_first_delivery() -> None:
    seen = MessageDeduper(maxlen=2)
    assert seen.first_seen("m1") is True
    assert seen.first_seen("m1") is False
    assert seen.first_seen("m2") is True
    assert seen.first_seen("m3") is True
    # m1 was evicted, so a late redelivery can be accepted again.
    assert seen.first_seen("m1") is True
    assert seen.first_seen("") is False


def test_chat_locks_serialize_same_chat() -> None:
    locks = ChatLocks()
    order: list[str] = []
    started = threading.Event()

    def first() -> None:
        order.append("first-start")
        started.set()
        time.sleep(0.05)
        order.append("first-end")

    def second() -> None:
        started.wait(timeout=1)
        order.append("second")

    t1 = threading.Thread(target=locks.run, args=("chat-a", first))
    t2 = threading.Thread(target=locks.run, args=("chat-a", second))
    t1.start()
    t2.start()
    t1.join(timeout=1)
    t2.join(timeout=1)
    assert order == ["first-start", "first-end", "second"]


def test_chat_locks_allow_different_chats_together() -> None:
    locks = ChatLocks()
    both_inside = threading.Barrier(2, timeout=1)
    errors: list[str] = []

    def hold() -> None:
        try:
            both_inside.wait()
        except threading.BrokenBarrierError:
            errors.append("blocked")

    t1 = threading.Thread(target=locks.run, args=("chat-a", hold))
    t2 = threading.Thread(target=locks.run, args=("chat-b", hold))
    t1.start()
    t2.start()
    t1.join(timeout=1)
    t2.join(timeout=1)
    assert errors == []
