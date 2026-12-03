"""Verify an upgrade from the previous voice schema in a disposable QA database."""

import json
import os
from uuid import uuid4

import django

django.setup()

from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from voice.models import AIRequestBudget, DemoRide, FinalReplay


assert os.environ["POSTGRES_DB"].startswith("qa_stage_06_02_"), "Use a dedicated empty QA database"
before = ("voice", "0005_demo_driver_preferences")
executor = MigrationExecutor(connection)
assert not executor.loader.applied_migrations, "Database already contains migrations"
executor.migrate([before])
legacy = executor.loader.project_state([before]).apps
session = uuid4()
state = {"stage": "offer", "replay": {"final_session": str(session)}}
timeline = [{"start": "2025-12-01 10:00:00", "end": "2025-12-01 10:10:00"}]
legacy.get_model("voice", "DemoRide").objects.create(pk=session, state=state, revision=3)
legacy.get_model("voice", "FinalReplay").objects.create(ride_id=session, timeline=timeline)

executor = MigrationExecutor(connection)
executor.migrate(executor.loader.graph.leaf_nodes())
ride = DemoRide.objects.get(pk=session)
assert ride.state == state
assert ride.revision == 3
assert ride.owner is None
assert FinalReplay.objects.get(pk=session).timeline == timeline
new_session = DemoRide.objects.create(pk=uuid4(), owner=uuid4())
assert new_session.owner is not None
budget = AIRequestBudget.objects.create(pk=uuid4(), maximum=5)
assert budget.used == 0
print(json.dumps({"empty_db": True, "upgraded_from": before[1], "legacy_state_preserved": True,
                  "legacy_owner_unassigned": True, "new_owner_persisted": True, "budget_table_writable": True}))
