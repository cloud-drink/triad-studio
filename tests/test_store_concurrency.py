"""回归测试：验证 Store 与 Studio.room 在多线程并发读写下不会触发 sqlite3 InterfaceError / 500。"""
from __future__ import annotations

import threading
from pathlib import Path

from studio.room import Studio
from studio.store import Store


def test_store_multithread_read_write_no_errors(tmp_path: Path):
    store = Store(tmp_path / "studio.db")
    room = store.create_room("并发测试")
    rid = room["id"]
    errors: list[tuple[str, str, str]] = []

    def writer(idx: int):
        for i in range(250):
            try:
                m = store.add_message(rid, "claude", "chat", f"w{idx}-{i}", status="streaming")
                store.update_message(m["id"], content=f"w{idx}-{i} done", status="done")
                store.update_agent_state(rid, "claude", last_seen=m["id"])
                if i % 25 == 0:
                    store.update_settings({"discussion_rounds": 3 + (i % 4)})
                    store.update_room_native_memory(rid, enabled=bool(i % 2), item_ids=[])
            except Exception as exc:
                errors.append((f"writer-{idx}", type(exc).__name__, str(exc)))
                break

    def reader(idx: int):
        for _ in range(300):
            try:
                store.get_settings()
                store.list_rooms()
                store.agent_state(rid, "claude")
                store.messages(rid, limit=60)
                store.get_room_native_memory(rid)
                store.list_coding_tasks(room_id=rid)
            except Exception as exc:
                errors.append((f"reader-{idx}", type(exc).__name__, str(exc)))
                break

    threads = [
        threading.Thread(target=writer, args=(0,)),
        threading.Thread(target=writer, args=(1,)),
        threading.Thread(target=reader, args=(0,)),
        threading.Thread(target=reader, args=(1,)),
        threading.Thread(target=reader, args=(2,)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    store.close()
    assert errors == [], f"多线程并发访问 Store 出现异常：{errors}"


def test_studio_room_concurrent_init_returns_single_instance(tmp_path: Path):
    studio = Studio(tmp_path, lock=False)
    room = studio.store.create_room("并发初始化")
    rid = room["id"]
    barrier = threading.Barrier(6)
    got: list[object] = []
    errors: list[Exception] = []

    def worker():
        try:
            barrier.wait()
            got.append(studio.room(rid))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    studio.store.close()
    assert errors == []
    assert len(got) == 6
    assert len({id(x) for x in got}) == 1
