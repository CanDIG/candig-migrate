"""Data model constants shared by the commands."""

# The 12 clinical tables in a v3 export, in katsu's order. Each is one CSV in
# clinical_data/ (when it has records) and one line per program in
# baseline_counts.txt.
CLINICAL_TABLES = (
    "donors",
    "primary_diagnoses",
    "specimens",
    "sample_registrations",
    "treatments",
    "systemic_therapies",
    "radiations",
    "surgeries",
    "follow_ups",
    "biomarkers",
    "comorbidities",
    "exposures",
)

# Columns of program_metadata_template.csv, from katsu's v4 Program model.
# `metadata`, `created` and `updated` are left out: ingest computes `metadata`
# and katsu sets the timestamps.
PROGRAM_METADATA_COLUMNS = (
    "program_id",
    "program_name",
    "program_description",
    "keywords",
    "status",
    "context",
    "participant_criteria",
    "principal_investigators",
    "lead_organizations",
    "collaborators",
    "funding_sources",
    "publication_links",
    "program_url",
    "pancan_cohort",
    "pancan_id",
)
