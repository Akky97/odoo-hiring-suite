import logging

from odoo import api, SUPERUSER_ID

_logger = logging.getLogger(__name__)


def _assessment_stage(env):
    return env.ref('etp_recruitment_suite.stage_assessment', raise_if_not_found=False)


def post_init_hook(env):
    """Slot the assessment column into the middle of the pipeline.

    The data record claims sequence 2, which ties with whatever Odoo already has
    there — and a tie is broken by id, so our column would land last. Pushing
    the later columns down by one puts it where it belongs, between
    qualification and the first interview.
    """
    stage = _assessment_stage(env)
    if not stage:
        return
    later = env['hr.recruitment.stage'].search([
        ('sequence', '>=', stage.sequence), ('id', '!=', stage.id),
    ], order='sequence desc')
    for other in later:
        other.sequence = other.sequence + 1
    _logger.info(
        "Assessment stage placed at sequence %s; %s later stages shifted down.",
        stage.sequence, len(later))

    # Point the refusal setting at the reason shipped with the module, unless
    # someone has already chosen one.
    params = env['ir.config_parameter'].sudo()
    key = 'etp_recruitment_assessment.refuse_reason_id'
    if not params.get_param(key):
        reason = env.ref(
            'etp_recruitment_suite.refuse_reason_assessment', raise_if_not_found=False)
        if reason:
            params.set_param(key, reason.id)


def uninstall_hook(env):
    """Leave the recruitment pipeline as if this module had never been installed.

    hr.applicant.stage_id is ondelete='restrict', so a candidate sitting in the
    assessment column would block the stage being removed and the uninstall
    would fail halfway. Move them on first — to the next column, or the previous
    one if the assessment stage was last.
    """
    stage = _assessment_stage(env)
    if not stage:
        return
    stranded = env['hr.applicant'].with_context(active_test=False).search(
        [('stage_id', '=', stage.id)])
    if stranded:
        stages = env['hr.recruitment.stage'].search(
            [('id', '!=', stage.id)], order='sequence, id')
        following = stages.filtered(lambda s: s.sequence >= stage.sequence)[:1]
        fallback = following or stages[-1:] or env['hr.recruitment.stage']
        if fallback:
            stranded.write({'stage_id': fallback.id})
            _logger.info(
                "Moved %s applicants out of the assessment stage into %r before uninstall.",
                len(stranded), fallback.name)
        else:
            _logger.warning(
                "No other recruitment stage to move %s applicants into.", len(stranded))

    # Undo the renumbering post_init did, so the pipeline is left with the
    # sequence numbers Odoo shipped rather than a gap where this column stood.
    later = env['hr.recruitment.stage'].search([
        ('sequence', '>', stage.sequence), ('id', '!=', stage.id),
    ], order='sequence')
    for other in later:
        other.sequence = other.sequence - 1

    env['ir.config_parameter'].sudo().search([
        ('key', '=like', 'etp_recruitment_assessment.%'),
    ]).unlink()
