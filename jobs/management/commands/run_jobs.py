import socket
import uuid

from django.core.management import call_command
from django.core.management.base import BaseCommand

from jobs.models import BackgroundJob


class Command(BaseCommand):
    help = "Rulează joburi din coada de fundal."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=10)
        parser.add_argument("--worker-id", default="")
        parser.add_argument("--recover-stale-minutes", type=int, default=30)
        parser.add_argument(
            "--enqueue-periodic",
            action="store_true",
            help="Pune întâi în coadă joburile periodice, în același proces.",
        )

    def handle(self, *args, **options):
        if options["enqueue_periodic"]:
            call_command("enqueue_periodic_jobs", stdout=self.stdout, stderr=self.stderr)

        worker_id = options["worker_id"] or f"{socket.gethostname()}:{uuid.uuid4()}"
        recovered = BackgroundJob.recover_stale(options["recover_stale_minutes"])
        if recovered:
            self.stdout.write(self.style.WARNING(f"Recovered stale jobs: {recovered}"))

        processed = 0
        for _ in range(options["limit"]):
            job = BackgroundJob.claim_next(worker_id=worker_id)
            if job is None:
                break
            try:
                result = job.execute()
            except Exception as exc:  # noqa: BLE001 - worker must continue with remaining jobs.
                self.stderr.write(self.style.ERROR(f"FAIL {job.id} {job.name}: {exc}"))
            else:
                processed += 1
                self.stdout.write(self.style.SUCCESS(f"OK {job.id} {job.name}: {result}"))

        self.stdout.write(self.style.SUCCESS(f"Jobs processed: {processed}"))
