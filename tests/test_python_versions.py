import httpx
import pytest

from app.services.python_versions import (
    PythonVersionService,
    parse_python_versions,
    validate_python_version,
)


def test_validate_python_version():
    assert validate_python_version("3.12") is True
    assert validate_python_version("3.13t") is True
    assert validate_python_version("3.15") is True
    assert validate_python_version("3.16t") is True
    assert validate_python_version("2.7") is False
    assert validate_python_version("3.12; rm -rf /") is False
    assert validate_python_version("invalid") is False


def test_parse_python_versions():
    assert parse_python_versions(python_version="3.12") == ["3.12"]
    assert parse_python_versions(python_versions="3.11, 3.12, 3.13t, 3.12") == ["3.11", "3.12", "3.13t"]
    assert parse_python_versions() == []

    with pytest.raises(ValueError, match="無效的 Python 版本格式"):
        parse_python_versions(python_versions="3.12,bad")


@pytest.mark.asyncio
async def test_python_version_service_fetch_and_cache(httpx_mock, mock_http_client):
    httpx_mock.add_response(
        url="https://endoflife.date/api/python.json",
        json=[
            {"cycle": "3.14", "eol": "2030-10-31"},
            {"cycle": "3.13", "eol": "2029-10-31"},
            {"cycle": "3.12", "eol": "2028-10-31"},
            {"cycle": "3.10", "eol": "2026-10-01"},
            {"cycle": "3.8", "eol": "2024-10-07"},
        ],
    )
    service = PythonVersionService(mock_http_client)
    res1 = await service.get_available_versions()
    assert res1["source"] == "endoflife.date"
    vers = [v["version"] for v in res1["versions"]]
    assert "3.14t" in vers
    assert "3.14" in vers
    assert "3.13t" in vers
    assert "3.8" not in vers
    eol_310 = next(v for v in res1["versions"] if v["version"] == "3.10")
    assert eol_310["is_eol"] is True

    # Second call hits diskcache without HTTP request
    res2 = await service.get_available_versions()
    assert res2["source"] == "cache"
    assert res2["versions"] == res1["versions"]


@pytest.mark.asyncio
async def test_python_version_service_fallback(httpx_mock, mock_http_client):
    httpx_mock.add_exception(httpx.ConnectError("offline"))
    service = PythonVersionService(mock_http_client)
    res = await service.get_available_versions()
    assert res["source"] == "fallback"
    assert any(v["version"] == "3.12" for v in res["versions"])
