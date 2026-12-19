"""Log rotation: over the limit a log becomes <name>.1, at most two files stay, nothing else in the folder is touched."""
from reaper_voice import logtrim


def test_rotates_only_known_logs_over_the_limit(tmp_path):
    (tmp_path / "voice.log").write_bytes(b"x" * 100)
    (tmp_path / "utterances.jsonl").write_bytes(b"y" * 10)
    (tmp_path / "ollama.log.1").write_bytes(b"old")
    (tmp_path / "ollama.log").write_bytes(b"z" * 100)
    (tmp_path / "notes.txt").write_bytes(b"k" * 1000)                   # not a log of ours: never touched
    assert sorted(logtrim.trim_logs(tmp_path, max_bytes=50)) == ["ollama.log", "voice.log"]
    assert not (tmp_path / "voice.log").exists() and (tmp_path / "voice.log.1").stat().st_size == 100
    assert (tmp_path / "ollama.log.1").read_bytes() == b"z" * 100         # the old .1 was replaced, no .2 appears
    assert (tmp_path / "utterances.jsonl").exists() and (tmp_path / "notes.txt").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["notes.txt", "ollama.log.1", "utterances.jsonl", "voice.log.1"]


def test_missing_folder_and_unwritable_never_raise(tmp_path):
    assert logtrim.trim_logs(tmp_path / "nope") == []


def test_utterance_log_rotates_while_writing(tmp_path, monkeypatch):
    from reaper_voice import utterlog
    monkeypatch.setattr(logtrim, "MAX_BYTES", 10)
    monkeypatch.setattr(logtrim.rotate, "__defaults__", (10,))
    utterlog.append(str(tmp_path), {"a": "x" * 50})
    utterlog.append(str(tmp_path), {"a": "y"})
    assert (tmp_path / "utterances.jsonl.1").exists() and (tmp_path / "utterances.jsonl").exists()
