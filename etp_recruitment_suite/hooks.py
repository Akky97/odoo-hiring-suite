"""Run each feature's install hooks, in dependency order."""
from . import assessment
from . import interview
from . import process


def post_init_hook(env):
    assessment.post_init_hook(env)
    interview.post_init_hook(env)
    process.post_init_hook(env)


def uninstall_hook(env):
    assessment.uninstall_hook(env)
    interview.uninstall_hook(env)
