from app.execution.live_output import LiveDeploymentOutput


def test_live_output_reassembles_lines_and_redacts_split_values():
    log = LiveDeploymentOutput()
    phase = "安装开始".encode()
    assert log.receive(phase[:2], b"") == {}
    assert log.receive(phase[2:] + b"\napi_to", b"") == {"stdout": "安装开始\n"}
    assert log.receive(b"ken=private-sample", b"") == {}
    assert log.receive(b"\nready", b"warning\n") == {
        "stdout": "api_token=[REDACTED]\n", "stderr": "warning\n",
    }
    assert log.receive(b"", b"", final=True) == {"stdout": "ready\n"}


def test_multiline_secret_is_suppressed_on_its_output_stream():
    log = LiveDeploymentOutput()
    assert log.receive(b"start\n", b"-----BEGIN PRIVATE KEY-----\n") == {
        "stdout": "start\n", "stderr": "[已隐藏潜在的多行凭据]\n",
    }
    assert log.receive(b"application ready\n", b"private-content\n-----END PRIVATE KEY-----\n") == {
        "stdout": "application ready\n",
    }
    assert log.receive(b"password: |\n  first-line\n", b"") == {"stdout": "[已隐藏潜在的多行凭据]\n"}
    assert log.receive(b"  second-line\n", b"") == {}


def test_preview_limit_keeps_later_output_out_of_events():
    log = LiveDeploymentOutput()
    update = log.receive(b"x" * (log.limit + 1) + b"\n", b"")
    assert list(update) == ["notice"]
    assert log.receive(b"extra\n", b"") == {}
