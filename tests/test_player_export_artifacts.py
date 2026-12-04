from __future__ import annotations

import os
import time

from fastapi.testclient import TestClient

import server
from core.infra.subtitle import export_artifacts


def test_subtitle_download_does_not_depend_on_live_session_and_expires(tmp_path, monkeypatch):
    monkeypatch.setattr(server.settings, "temp_dir", tmp_path)
    monkeypatch.setattr(server.player_manager, "get_session", lambda _sid: None)
    src = tmp_path / "subtitles.srt"
    src.write_bytes(b"first copy")
    first_id = "111111111111"
    snapshot = export_artifacts.store_player_artifacts(
        tmp_path, "export_artifacts", "session-one", first_id, {"srt": src},
    )["srt"]
    src.write_bytes(b"second copy")
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    url = f"/api/player/sessions/session-one/download/srt?artifact_id={first_id}"
    assert client.head(url).status_code == 200
    assert client.get(url).content == b"first copy"
    assert client.head(url.replace("session-one", "session-two")).status_code == 410

    directory = snapshot.parents[2]
    old = time.time() - 8 * 24 * 60 * 60
    os.utime(directory, (old, old))
    assert client.head(url).status_code == 410
    export_artifacts.prune_player_artifacts(tmp_path)
    assert not directory.exists()
    assert src.read_bytes() == b"second copy"


def test_mux_snapshot_copies_if_hardlinks_are_unavailable_and_bounds_retention(tmp_path, monkeypatch):
    src = tmp_path / "movie.mp4"
    src.write_bytes(b"video bytes")

    def unavailable(_source, _target):
        raise OSError("hardlink unavailable on this volume")

    monkeypatch.setattr(export_artifacts.os, "link", unavailable)
    monkeypatch.setattr(export_artifacts, "_MAX_SNAPSHOTS_PER_BUCKET", 1)
    first = export_artifacts.store_player_artifacts(tmp_path, "mux_artifacts", "sid", "222222222222", {"video": src},
                                                   prefer_hardlink=True)["video"]
    latest = export_artifacts.store_player_artifacts(tmp_path, "mux_artifacts", "sid", "333333333333", {"video": src},
                                                    prefer_hardlink=True)["video"]
    assert not first.exists()
    assert latest.read_bytes() == b"video bytes"
    assert src.read_bytes() == b"video bytes"
