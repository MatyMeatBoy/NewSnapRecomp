"""Resolve owner data beside a release or the developer's verified build."""
from pathlib import Path
import json
import os
import sys
import tempfile


def recomplauncher_data(root=None):
    """RecompLauncher's {data} folder when it started this program (RECOMPLAUNCHER=1), else None.

    Under the launcher nothing is read or written outside the game's folder and {data}: caches,
    build kits and temporary files go to {data}/cache. Outside it every path stays as before.
    """
    if os.environ.get('RECOMPLAUNCHER') != '1':
        return None
    data=os.environ.get('RECOMPLAUNCHER_DATA')
    if data:return Path(os.path.abspath(data))
    if root is None:
        from .upstream import ROOT as root   # the release folder, where the launcher puts {data}
    return Path(os.path.abspath(root))/'recompdata'


def inside_recomplauncher_folders(root, path):
    """True when path is in the game's folder or in RecompLauncher's {data} folder."""
    # Compared by name only: a folder outside is not even looked at.
    path=Path(os.path.normcase(os.path.abspath(path)))
    data=recomplauncher_data(root)
    folders=[Path(os.path.normcase(str(form))) for folder in (root,data) if folder is not None
             for form in (os.path.abspath(folder),Path(folder).resolve())]
    return any(path==folder or path.is_relative_to(folder) for folder in folders)


def stored_data_selection(root):
    """The GameData folder saved in launcher-settings.json, without checking it."""
    root=Path(root)
    try:
        with (root/'launcher-settings.json').open('rb') as stream:
            raw=stream.read(16385)
        if len(raw)>16384:return None
        value=json.loads(raw.decode('utf-8'))
        relative=value.get('game_data_relative')
        if isinstance(relative,str) and relative and not Path(relative).is_absolute():
            candidate=(root/relative).resolve()
            if candidate.is_relative_to(root.resolve()):return candidate
        absolute=value.get('game_data_path')
        if isinstance(absolute,str) and absolute and Path(absolute).is_absolute():return Path(absolute)
    except (OSError,ValueError,TypeError,AttributeError):
        pass
    return None


def _selected_data_dir(root):
    selected=stored_data_selection(root)
    if selected is not None and recomplauncher_data(root) is not None and not inside_recomplauncher_folders(root,selected):
        return None   # under RecompLauncher a GameData folder outside the game's folder is never used
    return selected


def find_data_dir(selected):
    selected=Path(selected).resolve()
    return next((p for p in (selected,selected/'GameData',selected/'newsnapGameData') if _has_inputs(p)),None)


def select_data_dir(root, selected):
    """Select existing owner inputs without copying, moving or modifying them."""
    root,selected=Path(root).resolve(),Path(selected).resolve()
    selected=find_data_dir(selected)
    if selected is None:
        raise ValueError('Elige una carpeta GameData con ExeFS y RomFS importados de tu juego.')
    path=root/'launcher-settings.json'
    try:
        raw=path.read_bytes()
        value=json.loads(raw.decode('utf-8')) if len(raw)<=16384 else {}
        if not isinstance(value,dict):value={}
    except (OSError,ValueError,TypeError):value={}
    value.pop('game_data_path',None);value.pop('game_data_relative',None)
    value.update({'game_data_relative':selected.relative_to(root).as_posix()} if selected.is_relative_to(root)
                 else {'game_data_path':str(selected)})
    root.mkdir(parents=True,exist_ok=True)
    descriptor,temporary=tempfile.mkstemp(prefix='launcher-settings.',suffix='.tmp',dir=root)
    try:
        with os.fdopen(descriptor,'w',encoding='utf-8') as stream:json.dump(value,stream,ensure_ascii=False,indent=2)
        os.replace(temporary,path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return selected


def _has_inputs(directory):
    """Cheap presence check only; verification separately hashes the owner inputs."""
    return all((directory/name).is_file()
               for name in ('exefs/main', 'exefs/sdk', 'romfs/romfs.bin'))


def _data_candidates(root):
    """Known portable layouts only; never enumerate an arbitrary directory tree."""
    root=Path(root)
    selected=_selected_data_dir(root)
    candidates=[selected] if selected is not None else []
    names=('GameData', 'newsnapGameData')
    candidates.extend(root/name for name in names)
    candidates.append(root)
    candidates.extend(root/outer/inner for outer in names for inner in names)
    if recomplauncher_data(root) is None:   # under RecompLauncher, never look beside the game's folder
        candidates.extend(root.parent/name for name in names)
        candidates.extend(root.parent/outer/inner for outer in names for inner in names)
    return list(dict.fromkeys(candidates))


def _discovered_data_dir(root):
    if not Path(root).is_dir():
        return None
    candidates=_data_candidates(root)
    # Complete imported inputs outrank stale settings and marker-only runtime stubs.
    for directory in candidates:
        if _has_inputs(directory):
            return directory
    # Assessment fixtures and pre-import runtime layouts still need marker lookup.
    for directory in candidates:
        if (directory / 'newsnap-game.json').is_file():
            return directory
    return None


def has_game_data(root):
    return _discovered_data_dir(root) is not None


def data_dir(root):
    return _discovered_data_dir(root) or Path(root) / 'GameData'


def is_release_layout(root):
    return bool(getattr(sys, 'frozen', False)) or has_game_data(root)


def runtime_dir(root):
    return data_dir(root) if is_release_layout(root) else Path(root) / 'build/updated'


def default_profile(root):
    return data_dir(root) / 'profile' if is_release_layout(root) else Path(root) / 'build/profile'


def shader_library_dir(root):
    return data_dir(root) / 'shader-libraries' if is_release_layout(root) else Path(root) / 'build/shader-unpack/programs'


def module_path(root):
    return data_dir(root) / 'exefs/main' if is_release_layout(root) else Path(root) / 'build/extracted/updated/exefs/main'
