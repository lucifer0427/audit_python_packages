import pytest

from app.services.osv_client import OSVClient


@pytest.mark.asyncio
async def test_query_vulnerabilities_found(httpx_mock, mock_http_client, sample_osv_response):
    client = OSVClient(mock_http_client)

    httpx_mock.add_response(json=sample_osv_response)

    # First call - populates cache
    vulns1 = await client.query_vulnerabilities("requests", "2.31.0")
    # Second call - should hit cache
    vulns2 = await client.query_vulnerabilities("requests", "2.31.0")

    assert len(vulns1) == 1
    assert vulns1 == vulns2
    assert vulns1[0].vuln_id == "GHSA-j8r2-6x86-q33q"
    assert vulns1[0].summary == "Potential denial of service in Requests"
    assert vulns1[0].severity == "MODERATE"
    assert "snyk.io" in vulns1[0].snyk_url


@pytest.mark.asyncio
async def test_query_vulnerabilities_not_found(httpx_mock, mock_http_client):
    client = OSVClient(mock_http_client)

    httpx_mock.add_response(json={})

    vulns = await client.query_vulnerabilities("safe-package", "1.0.0")
    assert len(vulns) == 0


@pytest.mark.asyncio
async def test_query_vulnerabilities_api_error(httpx_mock, mock_http_client):
    client = OSVClient(mock_http_client)

    httpx_mock.add_response(status_code=500)

    vulns = await client.query_vulnerabilities("requests", "2.31.0")
    assert len(vulns) == 0


@pytest.mark.asyncio
async def test_query_vulnerabilities_force_refresh(httpx_mock, mock_http_client, sample_osv_response):
    client = OSVClient(mock_http_client)

    httpx_mock.add_response(json={})
    httpx_mock.add_response(json=sample_osv_response)

    vulns1 = await client.query_vulnerabilities("requests", "2.31.0")
    assert vulns1 == []

    # Cache hit returns empty list without new HTTP call
    vulns2 = await client.query_vulnerabilities("requests", "2.31.0")
    assert vulns2 == []

    # force_refresh bypasses cache and sees new vulnerability
    vulns3 = await client.query_vulnerabilities("requests", "2.31.0", force_refresh=True)
    assert len(vulns3) == 1
    assert vulns3[0].vuln_id == "GHSA-j8r2-6x86-q33q"


@pytest.mark.asyncio
async def test_query_vulnerabilities_batch(httpx_mock, mock_http_client):
    client = OSVClient(mock_http_client)

    httpx_mock.add_response(
        url="https://api.osv.dev/v1/querybatch",
        json={
            "results": [
                {"vulns": [{"id": "GHSA-test-0001"}]},
                {"vulns": []},
            ]
        },
    )
    httpx_mock.add_response(
        url="https://api.osv.dev/v1/vulns/GHSA-test-0001",
        json={
            "id": "GHSA-test-0001",
            "summary": "Batch vuln detail",
            "severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}],
        },
    )

    res = await client.query_vulnerabilities_batch({"vuln-pkg": "1.0.0", "safe-pkg": "2.0.0"})
    assert "vuln-pkg" in res
    assert "safe-pkg" not in res
    assert res["vuln-pkg"][0].vuln_id == "GHSA-test-0001"
    assert res["vuln-pkg"][0].summary == "Batch vuln detail"
    assert res["vuln-pkg"][0].severity == "嚴重 (9.8)"

    # Second call should be fully satisfied from cache with no extra HTTP requests
    res_cached = await client.query_vulnerabilities_batch({"vuln-pkg": "1.0.0", "safe-pkg": "2.0.0"})
    assert res_cached == res


def test_extract_severity():
    # Use a dummy client for helper methods
    client = OSVClient(None)

    # CVSS V3 vector converted to Chinese label + score
    vuln = {"severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}]}
    assert client._extract_severity(vuln) == "嚴重 (9.8)"

    # Database specific
    vuln = {"database_specific": {"severity": "HIGH"}}
    assert client._extract_severity(vuln) == "HIGH"

    # Missing
    assert client._extract_severity({}) == "未知"


def test_cvss_to_level():
    client = OSVClient(None)
    assert client._cvss_to_level("9.5") == "嚴重"
    assert client._cvss_to_level("7.5") == "高"
    assert client._cvss_to_level("5.0") == "中"
    assert client._cvss_to_level("2.0") == "低"
    assert client._cvss_to_level("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H") == "嚴重 (9.8)"
    assert client._cvss_to_level("invalid") == "invalid"
