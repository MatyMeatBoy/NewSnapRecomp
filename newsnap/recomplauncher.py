"""Opt-in, windowless RecompLauncher adapter; normal launcher startup is unchanged."""
import argparse
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

from . import launcher_settings as settings
from .paths import (inside_recomplauncher_folders, recomplauncher_data, runtime_dir, select_data_dir,
                    stored_data_selection)


def handles(argv):
    return any(arg in ('--recomplauncher-prepare', '--recomplauncher-play') for arg in argv)


def arguments(argv):
    parser = argparse.ArgumentParser(description='NewSnapRecomp RecompLauncher integration')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--recomplauncher-prepare', action='store_true')
    mode.add_argument('--recomplauncher-play', action='store_true')
    parser.add_argument('--game', type=Path, help='Imported GameData folder or your base NSP/NSZ/XCI/XCZ')
    parser.add_argument('--update', type=Path, help='Your 2.0.1 update NSP/NSZ')
    parser.add_argument('--keys', type=Path, help='Your own prod.keys file; never copied into the release')
    parser.add_argument('--set', action='append', default=[], metavar='KEY=VALUE')
    args = parser.parse_args(argv)
    values = {}
    for option in args.set:
        key, separator, value = option.partition('=')
        if not separator:
            parser.error('--set requires KEY=VALUE')
        values[key] = value
    try:
        args.settings = settings.validate_settings(values)
    except ValueError as error:
        parser.error(str(error))
    return args


def offline_kit(root):
    """The public release bundles the exact kit. Never silently acquire another online."""
    from .build_kit import ensure_build_kit, _identity, _bundled_archive
    revision, _ = _identity(root)
    if not os.environ.get('NEWSNAP_BUILD_KIT') and _bundled_archive(root, revision, None) is None:
        raise ValueError('Extract the complete release package, including its build kit.')
    return Path(ensure_build_kit(root))


def _check_launcher_folders(root):
    """Under RecompLauncher refuse game data or a profile the game would use outside its folders.

    Nothing is copied or moved from an old place: the player sets up again (Set Up copies a picked
    GameData folder into the game's folder) or picks a profile inside it.
    """
    if recomplauncher_data(root) is None:
        return
    selected = stored_data_selection(root)
    if selected is not None and not inside_recomplauncher_folders(root, selected):
        raise ValueError(f"Your GameData folder is outside the game's folder ({selected}). "
                         'Press Set Up again in RecompLauncher and pick your copy.')
    profile = settings.load_profile(root)
    if not inside_recomplauncher_folders(root, profile):
        raise ValueError(f"Your NewSnap profile is outside the game's folder ({profile}). "
                         "Choose a profile inside the game's folder, then press Play again.")


def _ensure_writable_selection(root):
    """Copy a previously selected protected GameData before writes or play.

    Explicit --game folders already use this same owner-data copy protocol.
    Publish the new selection only after copying and validation succeed; never
    overwrite an existing data folder or mutate the original protected inputs.
    """
    from .paths import data_dir, find_data_dir
    from .data_location import is_writable_data, clone_readonly_data, estimate_copy_bytes
    source = find_data_dir(data_dir(root))
    if source is None or is_writable_data(source):
        return False
    destination = root / ('GameData-copy-' + uuid.uuid4().hex[:10])
    emit(.1, f'Copying read-only inputs to {destination} ({estimate_copy_bytes(source)/(1<<30):.2f} GiB)')
    copied = clone_readonly_data(source, destination, report=lambda text: emit(.2, text))
    select_data_dir(root, copied)
    return True


def prepare(root, args):
    from . import home_state, maintenance
    game=args.game
    launcher = recomplauncher_data(root) is not None
    if game is None and not launcher and os.environ.get('NEWSNAP_PENDING_DATA'):
        from .paths import has_game_data
        if not has_game_data(root):game=Path(os.environ['NEWSNAP_PENDING_DATA'])
    if game is not None:
        if game.is_dir():
            from .paths import find_data_dir
            from .data_location import is_writable_data,clone_readonly_data,estimate_copy_bytes
            source=find_data_dir(game)
            if source is None:raise ValueError('Select a supported imported GameData folder')
            # Under RecompLauncher a folder outside the game's folder is copied in, never used (or probed) in place.
            if (launcher and not inside_recomplauncher_folders(root, source)) or not is_writable_data(source):
                destination=root/('GameData-copy-'+uuid.uuid4().hex[:10])
                emit(.1,f'Copying read-only inputs to {destination} ({estimate_copy_bytes(source)/(1<<30):.2f} GiB)')
                source=clone_readonly_data(source,destination,report=lambda text:emit(.2,text))
            select_data_dir(root, source)
        else:
            from .importer import is_nup
            decrypted = is_nup(args.game)
            if not decrypted and (not args.update or not args.keys or not all(p.is_file() for p in (args.game,args.update,args.keys))):
                raise ValueError('A packaged base game needs --update (2.0.1) and --keys (your prod.keys).')
            kit = offline_kit(root)
            work = root / 'GameData-import'
            command = [kit/'python/python.exe','-B','-E','-s','-m','newsnap','import']
            if decrypted:
                command += ['--nup',args.game,'--work',work]
            else:
                hactool=next((p for p in (root/'tools/hactool.exe',root/'toolchain/hactool/hactool.exe') if p.is_file()),None)
                if hactool is None: raise ValueError('The complete release package must include hactool.exe.')
                command += ['--base',args.game,'--update',args.update,'--keys',args.keys,'--work',work,'--hactool',hactool]
            emit(.1,'Importing verified game content')
            maintenance.run_build_command(command,kit/'source',root/'logs/recomplauncher-import.log')
            select_data_dir(root, work / 'updated')
    _check_launcher_folders(root)
    _ensure_writable_selection(root)
    emit(.35, 'Verifying your game data')
    with settings.ProfileLock(settings.load_profile(root)):
        home_state.verify(root)
    if maintenance.assess_runtime(root)['needs_rebuild']:
        emit(.45, 'Building the game locally with the included tools')
        maintenance.rebuild_runtime(root, offline_kit(root))
    settings.validate_runtime_data(root)


def game_environment(root, overrides):
    env = settings.game_environment(root=root)
    current = settings.load_settings(runtime_dir(root) / 'newsnap.ini')
    combined = {**current, **overrides}
    settings.validate_video_combination(combined)
    values = dict(overrides)
    mode = os.environ.get('RECOMPLAUNCHER_MODE')
    if mode in ('bigpicture', 'desktop'):
        values.setdefault('fullscreen', '1' if mode == 'bigpicture' else '0')
    pad = os.environ.get('RECOMPLAUNCHER_PAD')
    if pad in ('xbox', 'playstation') and combined.get('pad_layout', 'auto') == 'auto':
        values.setdefault('pad_layout', pad)
    env.update({'AC_' + key.upper(): value for key, value in values.items()})
    env['SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS'] = '0'
    return env


def play(root, overrides):
    from .maintenance import assess_runtime
    _check_launcher_folders(root)
    copied = _ensure_writable_selection(root)
    if copied or assess_runtime(root)['needs_rebuild']:
        # Release updates keep imported data. Rebuild from it with this release's
        # bundled kit, without asking the player for their original containers again.
        prepare(root, argparse.Namespace(game=None))
    profile = settings.load_profile(root)
    with settings.ProfileLock(profile):
        if assess_runtime(root)['needs_rebuild']:
            raise ValueError('Run RecompLauncher setup to build or update the game first.')
        settings.validate_runtime_data(root)
        env = game_environment(root, overrides)
        logs = root / 'logs'
        logs.mkdir(parents=True, exist_ok=True)
        session = datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:8]
        hidden = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        preparation = settings.preparation_command(root)
        if preparation:
            emit(0.9, 'Preparing shaders and pipelines for this GPU')
            path = logs / f'recomplauncher-prepare-{session}.log'
            with path.open('x', encoding='utf-8') as log:
                result = subprocess.run(preparation, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT,
                                        creationflags=hidden)
            if result.returncode:
                emit(0.91, f'Pending shaders will compile during play. See {path}.')
            else:
                settings.clear_shader_preparation_required(root)

        def attempt(number):
            from .startup_assets import prepare_hd_shadows, warm_hd_assets
            if 'hd_shadows' not in overrides:
                env.pop('AC_HD_SHADOWS', None)
            report = lambda text: emit(0.95, text)
            prepare_hd_shadows(root, env, report=report, explicit=overrides.get('hd_shadows') == '1')
            if number == 1:
                warm_hd_assets(root, env, report=report)
            path = logs / f'recomplauncher-game-{session}-{number:03d}.log'
            with path.open('x', encoding='utf-8') as log:
                process = subprocess.Popen(settings.game_command(root, profile), cwd=root, env=env,
                    stdout=log, stderr=subprocess.STDOUT,
                    creationflags=hidden)
                return process.wait()

        code=settings.supervise_game(attempt)
        from .backup_settings import backup_after_session
        backup_after_session(root,profile,report=lambda text:emit(.99,text))
        return code


LOCK_FOLDER = 'newsnap-launcher-locks'   # launcher_settings.ProfileLock's default, inside the temp folder


@contextmanager
def _launcher_temp(root):
    """Under RecompLauncher keep temporary files, profile locks included, inside the game's folders.

    The setup step's TEMP is already the launcher's {install}/.recomplauncher-tmp. Play gets the system's
    own, so it uses {data}/cache/tmp instead (the game inherits it too). Both are removed when done.
    """
    data = recomplauncher_data(root)
    if data is None:
        yield
        return
    if inside_recomplauncher_folders(root, tempfile.gettempdir()):
        try:
            yield
        finally:
            shutil.rmtree(Path(tempfile.gettempdir()) / LOCK_FOLDER, ignore_errors=True)
        return
    folder = data / 'cache/tmp'
    shutil.rmtree(folder, ignore_errors=True)   # what a run that was ended left behind
    folder.mkdir(parents=True, exist_ok=True)
    names = ('TEMP', 'TMP', 'TMPDIR')
    saved, saved_dir = {name: os.environ.get(name) for name in names}, tempfile.tempdir
    os.environ.update({name: str(folder) for name in names})
    tempfile.tempdir = str(folder)
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        tempfile.tempdir = saved_dir
        shutil.rmtree(folder, ignore_errors=True)


def emit(ratio, text):
    if sys.stdout is not None:
        print(f'progress {ratio:g} {text}', flush=True)


def _attach_streams():
    # A PyInstaller windowed executable starts with sys.stdout/stderr=None even when
    # its caller supplies pipes. Adopt duplicate inherited handles; never open a console.
    if os.name != 'nt':
        return
    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.DuplicateHandle.restype = wintypes.BOOL
    for name, identifier in (('stdout', -11), ('stderr', -12)):
        if getattr(sys, name) is not None:
            continue
        handle = kernel.GetStdHandle(identifier & 0xffffffff)
        duplicate = wintypes.HANDLE()
        process = kernel.GetCurrentProcess()
        if handle and kernel.DuplicateHandle(process, handle, process, ctypes.byref(duplicate), 0, False, 2):
            fd = msvcrt.open_osfhandle(duplicate.value, os.O_WRONLY)
            setattr(sys, name, os.fdopen(fd, 'w', encoding='utf-8', buffering=1))


def main(argv, root):
    _attach_streams()
    try:
        args = arguments(argv)
    except SystemExit as error:
        return error.code
    root = Path(root).resolve()
    if recomplauncher_data(root) is not None:
        from .install_location import _can_write
        if not _can_write(root):
            # No LocalAppData copy under RecompLauncher (launcher_bootstrap): say what is wrong instead.
            if sys.stderr is not None:
                print(f"The game's folder can't be written to ({root}). Move the game to a library folder "
                      'you can write to, then press Set Up again.', file=sys.stderr, flush=True)
            return 2
    (root / 'logs').mkdir(parents=True, exist_ok=True)
    try:
        with _launcher_temp(root):
            if args.recomplauncher_prepare:
                (root / 'recomplauncher-ready.json').unlink(missing_ok=True)
                emit(0, 'Checking setup inputs')
                prepare(root, args)
                from .version import VERSION
                settings._atomic_write(root / 'recomplauncher-ready.json',
                    (json.dumps({'version': VERSION}) + '\n').encode('utf-8'))
                emit(1, 'Ready to play')
                return 0
            return play(root, args.settings)
    except (OSError, ValueError, RuntimeError) as error:
        message = str(error).replace('\n', ' ').replace('\r', ' ')
        with (root / 'logs/recomplauncher-setup.log').open('a', encoding='utf-8') as log:
            log.write(message + '\n')
        if sys.stderr is not None:
            print(message, file=sys.stderr, flush=True)
        return 2
