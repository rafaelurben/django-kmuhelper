"""
Exports a model to a CSV file
"""

import csv

from django.apps import apps
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Output the specified model as CSV"

    def add_arguments(self, parser):
        parser.add_argument(
            "model",
            nargs=1,
            type=str,
            help='Model name to export, like <app.model> or "members.Member"',
        )
        parser.add_argument(
            "outfile",
            nargs=1,
            type=str,
            help='Save path, like </path/to/outfile.csv> or "/data/members.csv"',
        )

    def handle(self, *args, **options):
        app_name, model_name = options["model"][0].split(".")
        model = apps.get_model(app_name, model_name)
        field_names = [f.name for f in model._meta.fields]
        with open(options["outfile"][0], "w", encoding="utf-8", newline="") as csvfile:
            writer = csv.writer(csvfile, quoting=csv.QUOTE_ALL, delimiter=",")
            writer.writerow(field_names)
            for instance in model.objects.all():
                writer.writerow([str(getattr(instance, f)) for f in field_names])
