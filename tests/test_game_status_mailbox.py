import threading
from pc_optimizer.game_status_mailbox import GameStatusMailbox


def test_worker_updates_are_coalesced_until_main_thread_is_ready():
    box = GameStatusMailbox()
    def worker():
        for pid in range(1000):
            box.publish([{'pid': pid, 'name': 'gmod.exe'}])
    task = threading.Thread(target=worker)
    task.start(); task.join()
    assert box.take() == [{'pid': 999, 'name': 'gmod.exe'}]
    assert box.take() is None


def test_game_exit_is_not_lost_as_an_empty_message():
    box = GameStatusMailbox()
    box.publish([{'name': 'gmod.exe'}]); box.publish([])
    assert box.take() == []
    assert box.take() is None


def test_snapshot_does_not_alias_worker_data_and_is_bounded():
    games = [{'pid': i} for i in range(100)]
    box = GameStatusMailbox(); box.publish(games)
    games[0]['pid'] = -1
    result = box.take()
    assert len(result) == 64 and result[0]['pid'] == 0
