import logging

_logger = logging.getLogger(__name__)


def _interview_stage(env):
    return env.ref('etp_recruitment_suite.stage_interview', raise_if_not_found=False)


def post_init_hook(env):
    """Slot the interview column into the pipeline.

    The data record claims a sequence that ties with an existing column, and
    ties break by id — which would put ours last. Pushing the later columns down
    by one lands it where it belongs.
    """
    stage = _interview_stage(env)
    if not stage:
        return
    later = env['hr.recruitment.stage'].search([
        ('sequence', '>=', stage.sequence), ('id', '!=', stage.id),
    ], order='sequence desc')
    for other in later:
        other.sequence = other.sequence + 1
    _logger.info("Interview stage placed at sequence %s; %s later stages shifted.",
                 stage.sequence, len(later))

    params = env['ir.config_parameter'].sudo()
    key = 'etp_recruitment_interview.refuse_reason_id'
    if not params.get_param(key):
        reason = env.ref('etp_recruitment_suite.refuse_reason_interview',
                         raise_if_not_found=False)
        if reason:
            params.set_param(key, reason.id)


def uninstall_hook(env):
    """Leave recruitment as if this module had never been installed.

    hr.applicant.stage_id is ondelete='restrict', so candidates sitting in the
    interview column would block the stage being deleted and fail the uninstall
    halfway. Move them on first, then put the sequence numbers back.
    """
    stage = _interview_stage(env)
    if not stage:
        return
    stranded = env['hr.applicant'].with_context(active_test=False).search(
        [('stage_id', '=', stage.id)])
    if stranded:
        others = env['hr.recruitment.stage'].search(
            [('id', '!=', stage.id)], order='sequence, id')
        fallback = others.filtered(lambda s: s.sequence >= stage.sequence)[:1] or others[-1:]
        if fallback:
            stranded.write({'stage_id': fallback.id})
            _logger.info("Moved %s applicants out of the interview stage into %r.",
                         len(stranded), fallback.name)

    for other in env['hr.recruitment.stage'].search(
            [('sequence', '>', stage.sequence), ('id', '!=', stage.id)], order='sequence'):
        other.sequence = other.sequence - 1

    env['ir.config_parameter'].sudo().search([
        ('key', '=like', 'etp_recruitment_interview.%'),
    ]).unlink()
