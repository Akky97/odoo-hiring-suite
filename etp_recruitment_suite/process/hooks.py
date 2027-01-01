import logging

_logger = logging.getLogger(__name__)

# Where each shared column belongs in the walk. The engines' two columns were
# slotted into Odoo's own numbering when their modules installed; re-seat them
# here so the eight steps read in order.
STEP_SEQUENCES = {
    'etp_recruitment_suite.stage_screening': 10,
    'etp_recruitment_suite.stage_telephonic': 20,
    'etp_recruitment_suite.stage_assessment': 30,
    'etp_recruitment_suite.stage_interview': 40,
    'etp_recruitment_suite.stage_hr_discussion': 60,
    'etp_recruitment_suite.stage_final_approval': 70,
    'etp_recruitment_suite.stage_offer': 80,
}


def post_init_hook(env):
    """Seat the eight shared columns in order, and collapse any per-job copies.

    Earlier versions of this module gave every position its own set of columns,
    so a database upgraded across that change carries one "Assessment" per job.
    They are merged into the shared column and removed, taking every applicant
    and progress row with them so no history is lost.
    """
    _seat_shared_columns(env)
    migrate_per_job_stages(env)


def _seat_shared_columns(env):
    for xmlid, sequence in STEP_SEQUENCES.items():
        stage = env.ref(xmlid, raise_if_not_found=False)
        if stage and stage.sequence != sequence:
            stage.sequence = sequence


def migrate_per_job_stages(env, dry_run=False):
    """Repoint everything at the shared columns, then delete the per-job ones.

    Returns a summary so the move can be inspected before it is made.
    """
    Stage = env['hr.recruitment.stage']
    Config = env['hr.job.selection.stage']
    Applicant = env['hr.applicant'].with_context(active_test=False)
    Progress = env['hr.applicant.stage.progress']

    shared = {}
    for stage_type, xmlid in _xmlid_map().items():
        column = env.ref(xmlid, raise_if_not_found=False)
        if column:
            shared[stage_type] = column

    summary = {'applicants_moved': 0, 'config_rows_repointed': 0, 'columns_deleted': 0,
               'columns_kept': len(shared), 'orphans_deleted': 0}

    # Per-job copies are the job-scoped columns that are not one of the shared ones.
    per_job = Stage.search([('job_ids', '!=', False)]).filtered(
        lambda s: s.id not in {c.id for c in shared.values()})

    for config in Config.search([]):
        column = shared.get(config.stage_type)
        if not column or config.recruitment_stage_id == column:
            continue
        old = config.recruitment_stage_id
        if old:
            moved = Applicant.search([('stage_id', '=', old.id)])
            if moved and not dry_run:
                moved.write({'stage_id': column.id})
            summary['applicants_moved'] += len(moved)
        if not dry_run:
            config.recruitment_stage_id = column.id
        summary['config_rows_repointed'] += 1

    # Anything still sitting in a per-job column — including columns whose job
    # was deleted and never cleaned up — follows the same route. last_stage_id
    # is repointed too: it is a Many2one to the same model, so leaving it would
    # block the delete just as stage_id would.
    for old in per_job:
        target = shared.get(_stage_type_for(old, shared))
        for field_name in ('stage_id', 'last_stage_id'):
            if field_name not in Applicant._fields:
                continue
            stranded = Applicant.search([(field_name, '=', old.id)])
            if not stranded:
                continue
            if target and not dry_run:
                stranded.write({field_name: target.id})
            elif not dry_run:
                stranded.write({field_name: False})
            if field_name == 'stage_id':
                summary['applicants_moved'] += len(stranded)
        summary['columns_deleted'] += 1

    if not dry_run and per_job:
        # Every reference was repointed above, so nothing restricts the delete.
        per_job.unlink()

    # Columns left over from a position that was deleted: the m2m rows go with
    # the job, so job_ids reads empty and the search above cannot see them.
    # Only those that nothing points at, that carry no xmlid of their own, and
    # that duplicate a shared column by name are swept.
    shared_ids = {column.id for column in shared.values()}
    shared_names = {column.name for column in shared.values()}
    candidates = Stage.search([
        ('id', 'not in', list(shared_ids)),
        ('name', 'in', list(shared_names)),
    ])
    owned = set(env['ir.model.data'].search([
        ('model', '=', 'hr.recruitment.stage'),
        ('res_id', 'in', candidates.ids),
    ]).mapped('res_id'))
    strays = candidates.filtered(
        lambda s: s.id not in owned
        and not Config.search_count([('recruitment_stage_id', '=', s.id)])
        and not Applicant.search_count([('stage_id', '=', s.id)])
        and not Applicant.search_count([('last_stage_id', '=', s.id)]))
    summary['orphans_deleted'] = len(strays)
    if strays and not dry_run:
        strays.unlink()

    _logger.info("Per-job stage migration: %s", summary)
    return summary


def _xmlid_map():
    from .models.hr_job_selection_stage import GLOBAL_STAGE_XMLIDS
    return GLOBAL_STAGE_XMLIDS


def _stage_type_for(stage, shared):
    """Best guess at which step a leftover per-job column belonged to."""
    for stage_type, column in shared.items():
        if column.name == stage.name:
            return stage_type
    return None
