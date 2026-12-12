"""无 GUI 发布工具；可直接执行，也可 python -m plugins.oss_publisher.cli。"""
import argparse
import json
from pathlib import Path
import signal
import sys
import threading

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from plugins.oss_publisher.worker import execute, error_event, redact, secret_values


def parser():
    root = argparse.ArgumentParser(description='UE Release 扫描、对比、发布与核验')
    commands = root.add_subparsers(dest='operation', required=True)
    scan = commands.add_parser('scan')
    publish = commands.add_parser('publish')
    for command in (scan, publish):
        command.add_argument('--dir', dest='release_dir', required=True)
        command.add_argument('--version', default='')
        command.add_argument('--project', dest='project_name', default='')
        command.add_argument('--channel', default='stable')
        command.add_argument('--include-readme', action='store_true')
        command.add_argument('--exclude', dest='exclude_globs', action='append', default=[])
    scan.add_argument('--out')
    scan.add_argument('--workers', type=int, default=0)
    diff = commands.add_parser('diff')
    diff.add_argument('--old', required=True)
    diff.add_argument('--new', required=True)
    diff.add_argument('--project', dest='project_name', default='')
    diff.add_argument('--old-version', default='old')
    diff.add_argument('--new-version', default='new')
    diff.add_argument('--markdown', action='store_true')
    diff.add_argument('--out')
    verify = commands.add_parser('verify')
    selection = verify.add_mutually_exclusive_group()
    selection.add_argument('--channel')
    selection.add_argument('--version')
    def add_storage_arguments(command, include_prefix=True):
        command.add_argument('--provider', dest='storage_provider', choices=('aliyun_oss', 'dogecloud'),
                             default=argparse.SUPPRESS,
                             help='存储服务商（默认 dogecloud，也可通过环境变量 STORAGE_PROVIDER 指定）')
        command.add_argument('--local-store')
        command.add_argument('--enable-local-store', dest='enable_local_store', action='store_true', default=argparse.SUPPRESS)
        command.add_argument('--enable-cloud-store', dest='enable_cloud_store', action='store_true', default=argparse.SUPPRESS)
        if include_prefix:
            command.add_argument('--prefix', default=argparse.SUPPRESS)
        command.add_argument('--concurrency', type=int, default=4)
        for name in ('endpoint', 'region', 'bucket'):
            command.add_argument('--' + name, default=argparse.SUPPRESS)

    for command in (publish, verify):
        add_storage_arguments(command)
    for name in ('remote-delete', 'remote-prune'):
        remote = commands.add_parser(name)
        remote.add_argument('--prefix', required=True, help='project prefix')
        confirmation = remote.add_mutually_exclusive_group()
        confirmation.add_argument('--confirm', action='store_true', help='execute deletion')
        confirmation.add_argument('--dry-run', action='store_true', help='preview only')
        remote.add_argument('--batch-size', type=int, default=500)
        add_storage_arguments(remote, include_prefix=False)
    publish.add_argument('--notes', dest='release_notes', default='')
    publish.add_argument('--latest-cache-control', default=argparse.SUPPRESS)
    publish.add_argument('--cdn-base-url', default=argparse.SUPPRESS)
    for flag in ('dry-run', 'skip-latest', 'force'):
        publish.add_argument('--' + flag, action='store_true')

    def add_pack_arguments(command):
        command.add_argument('--project-root', required=True)
        command.add_argument('--build-dir')
        command.add_argument('--cooked-dir')
        command.add_argument('--engine-dir')
        command.add_argument('--unrealpak')
        command.add_argument('--release-dir', default=None)
        command.add_argument('--project', dest='project_name', default='')
        command.add_argument('--pack-mode', choices=('io', 'pak'), default='io')
        command.add_argument('--strategy', choices=('patch', 'compact', 'full'), default='patch')
        command.add_argument('--split-size-mb', type=int, default=256)
        command.add_argument('--io-compression-format', default='Zlib')
        command.add_argument('--allow-shadowed-deletes', action='store_true')
        command.add_argument('--force-full-hash', action='store_true')
        command.add_argument('--dry-run', action='store_true')
        command.add_argument('--cook-index-path')

    pack = commands.add_parser('pack')
    add_pack_arguments(pack)
    combined = commands.add_parser('pack-and-publish')
    add_pack_arguments(combined)
    combined.add_argument('--version', default='')
    combined.add_argument('--channel', default='stable')
    add_storage_arguments(combined)
    combined.add_argument('--notes', dest='release_notes', default='')
    combined.add_argument('--latest-cache-control', default=argparse.SUPPRESS)
    combined.add_argument('--cdn-base-url', default=argparse.SUPPRESS)
    combined.add_argument('--include-readme', action='store_true')
    combined.add_argument('--skip-latest', action='store_true')
    combined.add_argument('--force', action='store_true')
    combined.add_argument('--verify-after-publish', action='store_true')
    cook = commands.add_parser('cook')
    cook.add_argument('--project-root', required=True)
    cook.add_argument('--engine-dir', default='')
    cook.add_argument('--build-dir', default=None)
    cook.add_argument('--cook-config', choices=('Shipping', 'Development'), default='Shipping')
    cook.add_argument('--shader-formats', default='SM6', help='目标着色器格式：PROJECT（沿用工程设置）、SM6、SM5 或 SM6,SM5（默认 SM6）')
    cook.add_argument('--pack-mode', choices=('io', 'pak'), default='io')
    cook.add_argument('--strategy', choices=('patch', 'compact', 'full'), default='patch')
    iterate = cook.add_mutually_exclusive_group()
    iterate.add_argument('--iterate', dest='iterate', action='store_true')
    iterate.add_argument('--no-iterate', dest='iterate', action='store_false')
    cook.set_defaults(iterate=None)
    cook_clean = cook.add_mutually_exclusive_group()
    cook_clean.add_argument('--clean-cooked', dest='clean_cooked_before_full_cook', action='store_true')
    cook_clean.add_argument('--no-clean-cooked', dest='clean_cooked_before_full_cook', action='store_false')
    cook.set_defaults(clean_cooked_before_full_cook=True)
    cook_refresh = cook.add_mutually_exclusive_group()
    cook_refresh.add_argument('--refresh-ufs-manifest', dest='refresh_ufs_manifest', action='store_true')
    cook_refresh.add_argument('--no-refresh-ufs-manifest', dest='refresh_ufs_manifest', action='store_false')
    cook.set_defaults(refresh_ufs_manifest=True)
    cook_warm = cook.add_mutually_exclusive_group()
    cook_warm.add_argument('--recook-after-cold-ddc', dest='recook_after_cold_ddc', action='store_true')
    cook_warm.add_argument('--no-recook-after-cold-ddc', dest='recook_after_cold_ddc', action='store_false')
    cook.set_defaults(recook_after_cold_ddc=True)
    stage = commands.add_parser('stage')
    stage.add_argument('--project-root', required=True)
    stage.add_argument('--engine-dir', default='')
    stage.add_argument('--build-dir', default=None)
    stage.add_argument('--cook-config', choices=('Shipping', 'Development'), default='Shipping')
    stage.add_argument('--shader-formats', default='SM6', help='目标着色器格式：PROJECT（沿用工程设置）、SM6、SM5 或 SM6,SM5（默认 SM6）')
    stage.add_argument('--platform', default='Win64')
    skip_cook_group = stage.add_mutually_exclusive_group()
    skip_cook_group.add_argument('--skip-cook', dest='skip_cook', action='store_true')
    skip_cook_group.add_argument('--with-cook', dest='skip_cook', action='store_false')
    stage.set_defaults(skip_cook=None)
    stage_clean = stage.add_mutually_exclusive_group()
    stage_clean.add_argument('--clean-cooked', dest='clean_cooked_before_full_cook', action='store_true')
    stage_clean.add_argument('--no-clean-cooked', dest='clean_cooked_before_full_cook', action='store_false')
    stage.set_defaults(clean_cooked_before_full_cook=True)
    stage_prune = stage.add_mutually_exclusive_group()
    stage_prune.add_argument('--prune-orphans', dest='prune_orphan_cooked_after_stage', action='store_true')
    stage_prune.add_argument('--no-prune-orphans', dest='prune_orphan_cooked_after_stage', action='store_false')
    stage.set_defaults(prune_orphan_cooked_after_stage=True)
    stage_warm = stage.add_mutually_exclusive_group()
    stage_warm.add_argument('--recook-after-cold-ddc', dest='recook_after_cold_ddc', action='store_true')
    stage_warm.add_argument('--no-recook-after-cold-ddc', dest='recook_after_cold_ddc', action='store_false')
    stage.set_defaults(recook_after_cold_ddc=True)
    clean_cooked = commands.add_parser('clean-cooked')
    clean_cooked.add_argument('--project-root', required=True)
    clean_cooked.add_argument('--platform', default='Win64')
    clean_cooked.add_argument('--all-platforms', action='store_true')
    clean_cooked.add_argument('--dry-run', action='store_true')
    return root


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    params = vars(parser().parse_args(argv))
    operation = params.pop('operation')
    worker_operation = (
        'pack_and_publish' if operation == 'pack-and-publish'
        else 'clean_cooked' if operation == 'clean-cooked'
        else operation
    )
    if operation == 'remote-delete':
        worker_operation = 'remote_delete_execute' if params.pop('confirm', False) else 'remote_delete_plan'
    elif operation == 'remote-prune':
        worker_operation = 'remote_prune_execute' if params.pop('confirm', False) else 'remote_prune_plan'
    if operation in ('remote-delete', 'remote-prune'):
        params.pop('dry_run', None)
    secrets = secret_values(params)
    cancel_event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: cancel_event.set())

    def emit(event):
        print(json.dumps(redact(event, secrets), ensure_ascii=False), file=sys.stderr, flush=True)

    try:
        data = execute(worker_operation, params, emit, cancel_event)
        if operation == 'diff':
            print(redact(data['report'], secrets), end='')
        else:
            print(json.dumps(redact(data, secrets), ensure_ascii=False, indent=2))
        return 0 if data.get('ok', True) else 1
    except Exception as exc:
        event, status = error_event(exc)
        emit(event)
        return status


if __name__ == '__main__':
    sys.exit(main())
