import os
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from voice.ai_budget import KINDS, remaining, run_id as configured_run_id
from voice.models import AIRequestBudget, DemoRide


class Command(BaseCommand):
    help = "Open, inspect or close a controlled AI run, or arm one manual STT upload."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("open", "status", "close", "arm"))
        parser.add_argument("run_id", type=UUID)
        parser.add_argument("--total", type=int)
        for kind in KINDS:
            parser.add_argument(f"--{kind}", type=int)

    def handle(self, action, run_id, **options):
        limits = {kind: options[kind] for kind in KINDS if options[kind] is not None}
        total = options["total"]
        if action == "open":
            if total is None or not 0 <= total <= 2147483647 or any(not 0 <= n <= total for n in limits.values()):
                raise CommandError("Specify a nonnegative total and component limits within that total.")
            try:
                AIRequestBudget.objects.create(pk=run_id, maximum=total, limits=limits)
            except IntegrityError:
                raise CommandError("Run ID already exists and cannot be reopened.") from None
        elif total is not None or limits:
            raise CommandError("Limits are only accepted when opening a fresh run.")
        if action == "arm":
            self.arm_manual_turn(run_id)
        if action == "close":
            AIRequestBudget.objects.filter(pk=run_id).update(closed=True)
        try:
            budget = AIRequestBudget.objects.get(pk=run_id)
        except AIRequestBudget.DoesNotExist:
            raise CommandError("Unknown budget run.") from None
        self.stdout.write(f"used={budget.used} total={budget.maximum} limits={budget.limits} "
                          f"attempts={budget.attempts} closed={budget.closed}")

    @transaction.atomic
    def arm_manual_turn(self, run_id):
        if os.getenv("DRIVEE_QA_MANUAL_VOICE") != "1" or run_id != configured_run_id():
            raise CommandError("Arm is available only for the configured manual QA run.")
        budget = AIRequestBudget.objects.select_for_update().filter(pk=run_id, closed=False).first()
        if budget is None or not remaining("stt"):
            raise CommandError("No STT budget remains for this run.")
        ride = DemoRide.objects.select_for_update().filter(
            pk=run_id, owner__isnull=False, state__replay__final_session=str(run_id),
        ).first()
        if ride is None:
            raise CommandError("Import the run's final Replay session before arming.")
        if ride.state.get("qa_manual_stt_attempts", 0) >= 5:
            raise CommandError("Manual STT limit reached.")
        if ride.state.get("qa_manual_stt_armed") is True:
            raise CommandError("One manual STT upload is already armed.")
        ride.state["qa_manual_stt_armed"] = True
        ride.save(update_fields=["state"])
        self.stdout.write("armed=1 (one manual STT upload)")
