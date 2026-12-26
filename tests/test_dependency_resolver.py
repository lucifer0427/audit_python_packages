import json
import subprocess
from unittest.mock import MagicMock, patch

from app.services.dependency_resolver import clear_cache, get_offline_download_urls, resolve_dependencies


def test_resolve_dependencies_success():
    def mock_run(cmd, **kwargs):
        resolved_file = cmd[5]
        with open(resolved_file, "w", encoding="utf-8") as f:
            f.write("# Compiled by uv\n\nrequests==2.31.0\nurllib3==2.0.0; python_version < '3.12'\n")
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=mock_run):
        new_content, pkgs = resolve_dependencies(b"requests\n", python_version="3.11")
        assert len(pkgs) == 2
        assert pkgs[0] == ("requests", "2.31.0")
        assert pkgs[1] == ("urllib3", "2.0.0")
        assert b"requests==2.31.0\nurllib3==2.0.0" in new_content


def test_resolve_dependencies_subprocess_error():
    with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, [], stderr="error")):
        new_content, pkgs = resolve_dependencies(b"requests\n")
        assert pkgs == []
        assert new_content == b"requests\n"


def test_resolve_dependencies_no_report():
    with patch("subprocess.run"):
        # subprocess.run succeeds but does not write resolved file
        new_content, pkgs = resolve_dependencies(b"requests\n")
        assert pkgs == []
        assert new_content == b"requests\n"


def test_resolve_dependencies_missing_metadata():
    def mock_run(cmd, **kwargs):
        resolved_file = cmd[5]
        with open(resolved_file, "w", encoding="utf-8") as f:
            f.write("requests\n")  # Invalid format, no ==
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=mock_run):
        new_content, pkgs = resolve_dependencies(b"requests\n")
        assert len(pkgs) == 0
        assert new_content == b"requests\n"


def test_resolve_dependencies_cache_hit():
    """Second call with same input should hit cache and skip subprocess."""
    clear_cache()

    content = b"requests\n"

    def mock_run(cmd, **kwargs):
        resolved_file = cmd[5]
        with open(resolved_file, "w", encoding="utf-8") as f:
            f.write("# Compiled by uv\n\nrequests==2.31.0\n")
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=mock_run) as mock_run:
        new_content1, pkgs1 = resolve_dependencies(content, python_version="3.11")
        assert len(pkgs1) == 1
        assert pkgs1[0] == ("requests", "2.31.0")

        # Second call — should hit cache, subprocess not called again
        new_content2, pkgs2 = resolve_dependencies(content, python_version="3.11")
        assert len(pkgs2) == 1
        assert pkgs2[0] == ("requests", "2.31.0")
        assert new_content1 == new_content2

        assert mock_run.call_count == 1


def test_get_offline_download_urls_cache_hit():
    """Second call with same input should hit cache and skip subprocess."""
    clear_cache()

    content = b"requests==2.31.0"

    def mock_run(cmd, **kwargs):
        report_file = cmd[6]
        with open(report_file, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "install": [
                        {
                            "metadata": {"name": "requests"},
                            "download_info": {"url": "https://example.com/requests-2.31.0-py2.py3-none-any.whl"},
                        }
                    ]
                },
                f,
            )
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=mock_run) as mock_run:
        result1 = get_offline_download_urls(content, python_version="3.11", platform="linux_x86_64")
        assert result1 == {"requests": "https://example.com/requests-2.31.0-py2.py3-none-any.whl"}

        # Second call — should hit cache
        result2 = get_offline_download_urls(content, python_version="3.11", platform="linux_x86_64")
        assert result2 == {"requests": "https://example.com/requests-2.31.0-py2.py3-none-any.whl"}

        assert mock_run.call_count == 1


def test_clear_cache():
    """clear_cache should empty the cache so subprocess is called again."""
    clear_cache()

    content = b"requests\n"

    def mock_run(cmd, **kwargs):
        resolved_file = cmd[5]
        with open(resolved_file, "w", encoding="utf-8") as f:
            f.write("# Compiled by uv\n\nrequests==2.31.0\n")
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=mock_run) as mock_run:
        resolve_dependencies(content, python_version="3.11")
        assert mock_run.call_count == 1

        # Clear cache, then call again — subprocess should be called again
        clear_cache()
        resolve_dependencies(content, python_version="3.11")
        assert mock_run.call_count == 2


def test_resolve_dependencies_detailed_platform_and_error():
    from app.services.dependency_resolver import resolve_dependencies_detailed

    clear_cache()
    captured = {}

    def mock_ok(cmd, **kwargs):
        captured["cmd"] = cmd
        resolved_file = cmd[5]
        with open(resolved_file, "w", encoding="utf-8") as f:
            f.write("requests==2.31.0\n")
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=mock_ok):
        res = resolve_dependencies_detailed(b"requests\n", python_version="3.13", platform="win_amd64")
        assert res.success is True
        assert "--python-platform" in captured["cmd"]
        assert "x86_64-pc-windows-msvc" in captured["cmd"]

    with patch(
        "subprocess.run",
        side_effect=subprocess.CalledProcessError(1, ["uv"], stderr="pkg-x only supports <3.14"),
    ):
        res_err = resolve_dependencies_detailed(b"pkg-x\n", python_version="3.14", platform="win_amd64")
        assert res_err.success is False
        assert "only supports <3.14" in (res_err.error_message or "")


def test_get_offline_download_urls_freethreaded_abi():
    clear_cache()
    captured = {}

    def mock_run(cmd, **kwargs):
        captured["cmd"] = cmd
        report_file = cmd[6]
        with open(report_file, "w", encoding="utf-8") as f:
            json.dump({"install": []}, f)
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=mock_run):
        get_offline_download_urls(b"requests==2.31.0", python_version="3.13t", platform="manylinux_2_17_x86_64")

    cmd = captured["cmd"]
    assert cmd[cmd.index("--python-version") + 1] == "3.13"
    assert "--implementation" in cmd
    assert cmd[cmd.index("--implementation") + 1] == "cp"
    assert "--abi" in cmd
    assert cmd[cmd.index("--abi") + 1] == "cp313t"


def test_get_offline_download_urls_fallback_without_only_binary():
    clear_cache()
    calls = []

    def mock_run(cmd, **kwargs):
        calls.append(cmd)
        if "--only-binary" in cmd:
            raise subprocess.CalledProcessError(1, cmd, stderr="No matching wheel for sdist-only")
        report_file = cmd[cmd.index("--report") + 1]
        with open(report_file, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "install": [
                        {
                            "metadata": {"name": "requests"},
                            "download_info": {"url": "https://files.example.com/requests-2.31.0-py3-none-any.whl"},
                        },
                        {
                            "metadata": {"name": "sdist-only"},
                            "download_info": {"url": "https://files.example.com/sdist_only-1.0.0.tar.gz"},
                        },
                    ]
                },
                f,
            )
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=mock_run):
        urls = get_offline_download_urls(b"requests\nsdist-only\n", python_version="3.14", platform="win_amd64")

    assert len(calls) == 2
    assert "--only-binary" in calls[0]
    assert "--only-binary" not in calls[1]
    assert urls["requests"].endswith(".whl")
    assert urls["sdist-only"].endswith(".tar.gz")
