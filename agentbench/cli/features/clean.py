"""Clear default local history by moving it into a recoverable archive.

With --docker, remove Docker resources that earlier runs left behind instead.
"""
from agentbench.cli.history import PROJECT_ROOT, archive_history, history_targets, protected_history
from .base import CommandFeature


def configure_parser(parser):
    parser.add_argument('--dry-run', action='store_true', help='List history without changing files.')
    parser.add_argument('-y', '--yes', action='store_true', help='Confirm cleanup without prompting; stop active runs first.')
    parser.add_argument('--docker', action='store_true',
                        help='Remove containers, networks and superseded images left by ended runs; history is untouched.')
    parser.add_argument('--all', action='store_true', dest='include_unowned',
                        help='With --docker: also remove resources whose owning process cannot be identified.')


def clean_docker(args, commands=None):
    """List, confirm and remove abandoned Docker resources."""
    from agentbench.runtime.docker import image_retention, reaper
    from agentbench.runtime.docker.command import DockerCommandRunner
    commands = commands or DockerCommandRunner()
    orphans = reaper.scan(commands, include_unowned=args.include_unowned)
    secrets = reaper.secret_directories(include_unowned=args.include_unowned)
    repositories = image_retention.repositories(commands)
    for orphan in orphans:
        print(f'  {orphan.kind} {orphan.name} ({orphan.role}, {orphan.state})')
    for path in secrets:
        print(f'  interceptor configuration {path}')
    print(f'{len(orphans)} abandoned container(s)/network(s), {len(secrets)} configuration directory(ies); '
          f'{len(repositories)} image repository(ies) keep their newest {image_retention.DEFAULT_KEEP} tags.')
    if not args.include_unowned:
        print('Resources of running ABB processes are kept. Resources from before ownership labels need --all.')
    if args.dry_run:
        return 0
    if args.include_unowned and orphans and not args.yes:
        print('--all cannot tell a running chat or Suite from an abandoned one.')
        if input('Remove everything listed above? [y/N]: ').strip().lower() not in ('y', 'yes'):
            print('Cancelled; Docker unchanged.')
            return 0
    report = reaper.reap(commands, include_unowned=args.include_unowned)
    images = [tag for repository in repositories for tag in image_retention.prune_repository(commands, repository)]
    print(f'Removed {len(report.removed)} resource(s) and {len(images)} superseded image tag(s).')
    for name in report.failed:
        print(f'  Could not remove {name}')
    return 1 if report.failed else 0


def execute(args):
    try:
        if args.docker:
            return clean_docker(args)
        if args.include_unowned:
            print('--all applies only with --docker.')
            return 1
        targets = history_targets(PROJECT_ROOT)
        protected = protected_history(PROJECT_ROOT)
        if protected:
            print('Retained for saved Suites and their Attempt history:')
            for target, suites in protected.items():
                print(f'  {target.name} ({len(suites)} saved Suite(s))')
        if not targets:
            print('No unreferenced local result history to clean.' if protected else 'No local result history to clean.')
            return 0
        print(f'History root: {PROJECT_ROOT / "results"}')
        for target in targets:
            print(f'  {target.name}')
        print('Scope: unreferenced top-level entries under results; saved Suites and referenced artifacts stay in place.')
        print('Agent source, .env, registry status, Docker images and custom output paths are unchanged.')
        print('Stop active runs and viewers before cleaning. History is archived, not permanently erased.')
        if args.dry_run:
            return 0
        if not args.yes and input('Move this history to cache/history-trash? [y/N]: ').strip().lower() not in ('y', 'yes'):
            print('Cancelled; history unchanged.')
            return 0
        archive = archive_history(targets, PROJECT_ROOT)
        print(f'Cleared {len(targets)} top-level entries. Recoverable archive: {archive}')
        print('To restore, stop runs/viewers and move archive contents back into results without overwriting newer files.')
        return 0
    except (KeyboardInterrupt, EOFError):
        print('Cleanup interrupted; check cache/history-trash if moving had started.')
        return 130
    except (OSError, ValueError, RuntimeError) as exc:
        print(f'Cleanup failed: {exc}')
        return 1


FEATURE = CommandFeature(name='clean', help='Archive unreferenced local result history.',
                         description=__doc__, configure=configure_parser, execute=execute)
