"""Fixtures for the channel service tests (the doubles live in kit.py)."""

import pytest

from pai.channels.service import ChannelService
from pai.config.models.channels import ChannelsConfig
from tests.channels.kit import Audit, Clock, Fleet


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def fleet():
    return Fleet()


@pytest.fixture
def audit():
    return Audit()


@pytest.fixture
def make_service(fleet, clock, audit):
    def make(**cfg):
        files = cfg.pop("files", True)

        async def has_files(device_id):
            return files

        svc = ChannelService(
            devices=fleet,
            config=ChannelsConfig(**cfg),
            clock=clock,
            wall=clock.wall,
            has_files_plugin=has_files,
            audit=audit,
        )
        svc.note_device_kinds("srv", ["log.tail/1"])
        svc.note_device_kinds("phone", ["log.tail/1"])
        return svc

    return make


@pytest.fixture
def svc(make_service):
    return make_service()
