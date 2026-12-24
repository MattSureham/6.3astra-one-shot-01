from pathlib import Path

import pytest

from astra.db import Database
from astra.projects import AgentInput, ProjectInput, create_project, create_session, save_agent


@pytest.fixture
def db(tmp_path: Path):
    return Database(tmp_path / "data")


@pytest.fixture
def team(db):
    with db.tx(write=True) as c:
        p = create_project(c, db.home, ProjectInput(name="Fixture"))
        pid = p["id"]
        first = save_agent(c, pid, AgentInput(name="Atlas", role="designer", orchestrator=True))
        second = save_agent(c, pid, AgentInput(name="Luna", role="writer"))
        s1 = create_session(c, pid, first["id"], "One")
        s2 = create_session(c, pid, second["id"], "Two")
        return pid, first, second, s1, s2
