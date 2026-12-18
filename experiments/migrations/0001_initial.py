
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
    ]

    operations = [
        migrations.CreateModel(
            name='Experiment',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('title', models.CharField(max_length=120)),
                ('hypothesis', models.TextField(blank=True)),
                ('control', models.CharField(default='A', max_length=30)),
                ('traffic', models.JSONField(default=dict)),
                ('min_users', models.PositiveIntegerField(default=300)),
                ('enrollment_end', models.DateField(blank=True, null=True)),
                ('data_through', models.DateTimeField(blank=True, null=True)),
                ('source', models.CharField(blank=True, max_length=120)),
                ('demo_key', models.CharField(blank=True, max_length=40, null=True, unique=True)),
                ('resolution', models.CharField(blank=True, max_length=30)),
                ('decision_note', models.TextField(blank=True)),
                ('created', models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name='Metric',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('title', models.CharField(max_length=80)),
                ('kind', models.CharField(max_length=20)),
                ('role', models.CharField(max_length=20)),
                ('events', models.JSONField(default=list)),
                ('window', models.PositiveIntegerField(default=48)),
                ('delay', models.PositiveIntegerField(default=0)),
                ('direction', models.CharField(default='higher', max_length=8)),
                ('tolerance', models.FloatField(default=0)),
                ('exploratory', models.BooleanField(default=False)),
                ('experiment', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='metrics', to='experiments.experiment')),
            ],
            options={
                'ordering': ['id'],
            },
        ),
        migrations.CreateModel(
            name='Event',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('event_id', models.CharField(max_length=160)),
                ('subject', models.CharField(max_length=160)),
                ('name', models.CharField(max_length=80)),
                ('at', models.DateTimeField()),
                ('value', models.DecimalField(blank=True, decimal_places=4, max_digits=18, null=True)),
                ('experiment', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='events', to='experiments.experiment')),
            ],
            options={
                'indexes': [models.Index(fields=['experiment', 'subject', 'at'], name='experiments_experim_9b5010_idx')],
            },
        ),
        migrations.CreateModel(
            name='Assignment',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('subject', models.CharField(max_length=160)),
                ('variant', models.CharField(max_length=30)),
                ('at', models.DateTimeField()),
                ('device', models.CharField(blank=True, max_length=60)),
                ('channel', models.CharField(blank=True, max_length=60)),
                ('experiment', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='assignments', to='experiments.experiment')),
            ],
            options={
                'indexes': [models.Index(fields=['experiment', 'subject', 'at'], name='experiments_experim_bb3533_idx')],
            },
        ),
    ]
