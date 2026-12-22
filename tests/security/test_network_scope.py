"""NetworkScope accepts a url or a host/port pair and only allowlisted hosts (ISS-0008)."""

import pytest

from pai.common.enums.permission import Origin, PermissionAction, PermissionResource, PrincipalType
from pai.config.models.security import AuthorizationConfig
from pai.security.authorization.request import Actor, AuthorizationRequest, ResourceRef
from pai.security.scopes.network import NetworkScope


def _evaluate(parameters: dict, hosts: list[str]) -> bool:
    request = AuthorizationRequest(
        subject=Actor(PrincipalType.PLUGIN, "system_server"),
        action=PermissionAction.REQUEST,
        resource=ResourceRef(PermissionResource.NETWORK, None),
        parameters=parameters,
        context={"network_hosts": hosts},
        origin=Origin.USER_DIRECT,
    )
    return NetworkScope.evaluate(request, None).allowed


def test_host_and_port_on_the_allowlist_is_allowed():
    assert _evaluate({"host": "db.example.com", "port": 5432}, ["example.com"])
    assert _evaluate({"host": "10.0.0.5", "port": "22"}, ["*"])


@pytest.mark.parametrize(
    "parameters",
    [
        {"host": "evil.test", "port": 80},
        {"host": "example.com", "port": 0},
        {"host": "example.com", "port": 70000},
        {"host": "example.com/../x"},
        {"port": 80},
        {"host": "example.com", "port": True},
    ],
)
def test_other_hosts_bad_ports_and_odd_hosts_are_refused(parameters):
    assert not _evaluate(parameters, ["example.com"])


def test_no_configured_hosts_still_denies_everything():
    assert not _evaluate({"host": "example.com", "port": 80}, [])
    assert not _evaluate({"url": "https://example.com"}, [])


def test_url_form_still_works():
    assert _evaluate({"url": "https://api.example.com/x"}, ["example.com"])
    assert not _evaluate({"url": "ftp://example.com"}, ["example.com"])


def test_config_field_defaults_to_empty():
    assert AuthorizationConfig().network_hosts == []
