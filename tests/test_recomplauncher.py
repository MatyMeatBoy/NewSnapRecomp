import contextlib
import importlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import shutil
import unittest
from unittest.mock import patch

try:
    adapter = importlib.import_module('newsnap.recomplauncher')
except ModuleNotFoundError:
    adapter = None


class RecompLauncherTests(unittest.TestCase):
    def readonly_selection(self, root):
        source = root/'existing'
        for name in ('exefs/main', 'exefs/sdk', 'romfs/romfs.bin'):
            path = source/name; path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'original fixture')
        adapter.select_data_dir(root, source)
        return source

    def test_prepare_existing_readonly_selection_without_game_argument_is_copied(self):
        from newsnap.paths import data_dir
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            root = Path(folder); source = self.readonly_selection(root)
            def clone(original, destination, **kwargs):
                self.assertEqual(original, source)
                self.assertFalse(destination.exists())
                return Path(shutil.copytree(original, destination))
            with patch('newsnap.data_location.is_writable_data', side_effect=lambda path: path != source), \
                 patch('newsnap.data_location.estimate_copy_bytes', return_value=1024), \
                 patch('newsnap.data_location.clone_readonly_data', side_effect=clone) as copy, \
                 patch('newsnap.home_state.verify') as verify, \
                 patch('newsnap.maintenance.assess_runtime', return_value={'needs_rebuild':False}), \
                 patch('newsnap.launcher_settings.validate_runtime_data'):
                adapter.prepare(root, adapter.arguments(['--recomplauncher-prepare']))
            copy.assert_called_once()
            verify.assert_called_once_with(root)
            self.assertNotEqual(data_dir(root), source)
            self.assertEqual((source/'exefs/main').read_bytes(), b'original fixture')

    def test_play_copies_readonly_selection_even_when_old_runtime_is_current(self):
        from newsnap.paths import data_dir
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            root = Path(folder); source = self.readonly_selection(root)
            with patch('newsnap.data_location.is_writable_data', side_effect=lambda path: path != source), \
                 patch('newsnap.data_location.estimate_copy_bytes', return_value=1024), \
                 patch('newsnap.data_location.clone_readonly_data', side_effect=lambda original, destination, **kw: Path(shutil.copytree(original, destination))) as copy, \
                 patch.object(adapter, 'prepare') as prepare, \
                 patch('newsnap.maintenance.assess_runtime', return_value={'needs_rebuild':False}), \
                 patch('newsnap.launcher_settings.validate_runtime_data'), \
                 patch('newsnap.startup_assets.prepare_hd_shadows'), \
                 patch.object(adapter.subprocess, 'Popen') as process:
                process.return_value.wait.return_value = 0
                self.assertEqual(adapter.play(root, {}), 0)
            copy.assert_called_once()
            prepare.assert_called_once()
            self.assertNotEqual(data_dir(root), source)

    def test_failed_readonly_copy_never_verifies_or_starts_old_selection(self):
        from newsnap.paths import data_dir
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            root = Path(folder); source = self.readonly_selection(root)
            with patch('newsnap.data_location.is_writable_data', return_value=False), \
                 patch('newsnap.data_location.estimate_copy_bytes', return_value=1024), \
                 patch('newsnap.data_location.clone_readonly_data', side_effect=ValueError('copy failed')), \
                 patch('newsnap.home_state.verify') as verify, \
                 patch.object(adapter.subprocess, 'Popen') as process:
                with self.assertRaisesRegex(ValueError, 'copy failed'):
                    adapter.prepare(root, adapter.arguments(['--recomplauncher-prepare']))
                with self.assertRaisesRegex(ValueError, 'copy failed'):
                    adapter.play(root, {})
            self.assertEqual(data_dir(root), source)
            verify.assert_not_called(); process.assert_not_called()

    def setUp(self):
        self.assertIsNotNone(adapter, 'RecompLauncher opt-in adapter is missing')

    def test_regular_launcher_arguments_are_not_claimed(self):
        for args in ([], ['--play'], ['--prepare'], ['--selftest-launcher'], ['--apply-update', 'job.json']):
            self.assertFalse(adapter.handles(args))
        self.assertTrue(adapter.handles(['--recomplauncher-play']))
        self.assertTrue(adapter.handles(['--recomplauncher-prepare']))

    def test_unknown_options_and_invalid_video_combinations_fail_before_start(self):
        for args in (['--set=fps=999'], ['--set=unsafe=value'], ['--set=fps'], ['--unknown']):
            with self.subTest(args=args), tempfile.TemporaryDirectory() as folder:
                with patch.object(adapter, 'play') as play, contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(adapter.main(['--recomplauncher-play', *args], Path(folder)), 2)
                    play.assert_not_called()

    def test_explicit_settings_survive_environment_sanitizing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.dict(os.environ, {'RECOMPLAUNCHER_MODE':'bigpicture', 'RECOMPLAUNCHER_PAD':'playstation',
                                         'AC_FPS':'30', 'AC_INPUT':'unwanted'}, clear=True):
                env = adapter.game_environment(root, {'fps':'144', 'fullscreen':'0'})
            self.assertEqual(env['AC_FPS'], '144')
            self.assertEqual(env['AC_FULLSCREEN'], '0')
            self.assertEqual(env['AC_PAD_LAYOUT'], 'playstation')
            self.assertEqual(env['SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS'], '0')
            self.assertNotIn('AC_INPUT', env)

    def test_desktop_and_bigpicture_defaults_do_not_write_ini(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for mode, expected in [('desktop','0'),('bigpicture','1')]:
                with patch.dict(os.environ, {'RECOMPLAUNCHER_MODE':mode}, clear=True):
                    self.assertEqual(adapter.game_environment(root,{})['AC_FULLSCREEN'], expected)
            self.assertFalse(list(root.rglob('*.ini')))

    def test_bad_pad_hint_does_not_become_a_runtime_option(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'RECOMPLAUNCHER_PAD':'invalid'}, clear=True):
            env=adapter.game_environment(Path(folder), {})
            self.assertNotIn('AC_PAD_LAYOUT',env)

    def test_folder_preparation_reuses_existing_verifiers_and_builder(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); data=root/'existing';data.mkdir()
            for name in ('exefs/main','exefs/sdk','romfs/romfs.bin'):
                p=data/name;p.parent.mkdir(exist_ok=True);p.write_bytes(b'fixture')
            args=adapter.arguments(['--recomplauncher-prepare','--game',str(data)])
            with patch('newsnap.home_state.verify', return_value={'verified':True}) as verify, \
                 patch('newsnap.maintenance.assess_runtime', return_value={'needs_rebuild':False}), \
                 patch('newsnap.launcher_settings.validate_runtime_data') as validate, \
                 patch('newsnap.build_kit.ensure_build_kit') as kit:
                adapter.prepare(root,args)
            verify.assert_called_once_with(root)
            validate.assert_called_once_with(root)
            kit.assert_not_called()
            self.assertEqual(json.loads((root/'launcher-settings.json').read_text())['game_data_relative'], 'existing')

    def test_encrypted_container_requires_update_and_explicit_keys_before_import(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); base=root/'base.nsp';base.write_bytes(b'fixture')
            args=adapter.arguments(['--recomplauncher-prepare','--game',str(base)])
            with patch('newsnap.importer.import_game') as imp:
                with self.assertRaisesRegex(ValueError,'update.*keys|keys.*update'):
                    adapter.prepare(root,args)
                imp.assert_not_called()

    def test_failed_preparation_is_nonzero_and_does_not_mark_ready(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            with contextlib.redirect_stderr(io.StringIO()), patch.object(adapter,'prepare',side_effect=ValueError('Wrong game')):
                self.assertEqual(adapter.main(['--recomplauncher-prepare','--game=bad'], root), 2)
            self.assertFalse((root/'recomplauncher-ready.json').exists())

    def test_completed_setup_alone_writes_ready_marker_and_progress(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); out=io.StringIO()
            with patch.object(adapter,'prepare'), contextlib.redirect_stdout(out):
                self.assertEqual(adapter.main(['--recomplauncher-prepare','--game=fixture'],root),0)
            self.assertTrue((root/'recomplauncher-ready.json').is_file())
            self.assertIn('progress 1 ',out.getvalue())

    def test_no_implicit_download_without_bundled_or_explicit_kit(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ,{},clear=True):
            from newsnap.version import VERSION
            (Path(folder)/'MANIFEST.json').write_text(json.dumps({'version':VERSION,'source_revision':'a'*40}))
            (Path(folder)/'build-kits').mkdir()
            (Path(folder)/'build-kits/unrelated.zip').write_bytes(b'not the exact release kit')
            with patch('newsnap.build_kit.ensure_build_kit') as acquire:
                with self.assertRaisesRegex(ValueError,'kit|package'):
                    adapter.offline_kit(Path(folder))
                acquire.assert_not_called()

    def test_failed_reprepare_invalidates_previous_ready_marker(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'recomplauncher-ready.json').write_text('{}')
            with contextlib.redirect_stderr(io.StringIO()), patch.object(adapter,'prepare',side_effect=ValueError('Wrong game')):
                self.assertEqual(adapter.main(['--recomplauncher-prepare','--game=bad'],root),2)
            self.assertFalse((root/'recomplauncher-ready.json').exists())

    def test_explicit_incompatible_video_combination_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                adapter.game_environment(Path(folder), {'upscaling':'off','frame_gen':'fsr'})

    def test_preserves_explicit_user_controller_layout(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ,{'RECOMPLAUNCHER_PAD':'xbox'},clear=True):
            with patch('newsnap.launcher_settings.load_settings',return_value={'pad_layout':'nintendo'}):
                self.assertNotIn('AC_PAD_LAYOUT',adapter.game_environment(Path(folder),{}))

    def test_updated_release_rebuilds_without_requiring_the_original_dump_again(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            with patch('newsnap.maintenance.assess_runtime',side_effect=[{'needs_rebuild':True},{'needs_rebuild':False}]), \
                 patch.object(adapter,'prepare') as prepare, \
                 patch('newsnap.launcher_settings.validate_runtime_data'), \
                 patch.object(adapter.subprocess,'Popen') as process, \
                 patch('newsnap.startup_assets.prepare_hd_shadows'):
                process.return_value.wait.return_value=0
                self.assertEqual(adapter.play(root,{}),0)
                prepare.assert_called_once()
                self.assertIsNone(prepare.call_args.args[1].game)

    def test_play_keeps_lock_through_reserved_restart_and_reports_crash(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);profile=root/'profile';profile.mkdir()
            state={'locked':False};calls=[]
            class Lock:
                def __init__(self,path): self.path=path
                def __enter__(self):state['locked']=True
                def __exit__(self,*args):state['locked']=False
            class Process:
                def wait(self):return 75 if len(calls)==1 else 9
            def start(command,**kw):
                self.assertTrue(state['locked']);calls.append(command);return Process()
            with patch('newsnap.launcher_settings.load_profile',return_value=profile), \
                 patch('newsnap.launcher_settings.ProfileLock',Lock), \
                 patch('newsnap.launcher_settings.validate_runtime_data'), \
                 patch('newsnap.maintenance.assess_runtime',return_value={'needs_rebuild':False}), \
                 patch.object(adapter.subprocess,'Popen',side_effect=start), \
                 patch('newsnap.startup_assets.prepare_hd_shadows') as assets:
                self.assertEqual(adapter.play(root, {}),9)
                self.assertEqual(assets.call_count,2)
            self.assertEqual(len(calls),2)
            self.assertNotIn('--boot',calls[0])
            self.assertFalse(state['locked'])
            self.assertEqual(len(list((root/'logs').glob('recomplauncher-game-*.log'))),2)


    def test_play_prepares_graphics_automatically_before_starting(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            stages = []
            def stage(name):
                def run(*args, **kwargs):
                    stages.append(name)
                    return SimpleNamespace(returncode=0, wait=lambda: 0)
                return run
            with patch('newsnap.maintenance.assess_runtime', return_value={'needs_rebuild': False}), \
                 patch('newsnap.launcher_settings.validate_runtime_data'), \
                 patch('newsnap.launcher_settings.preparation_command', return_value=['prepare']), \
                 patch.object(adapter.subprocess, 'run', side_effect=stage('shaders')), \
                 patch.object(adapter.subprocess, 'Popen', side_effect=stage('play')), \
                 patch('newsnap.startup_assets.prepare_hd_shadows', side_effect=stage('shadows')), \
                 patch('newsnap.startup_assets.warm_hd_assets', side_effect=stage('textures')):
                self.assertEqual(adapter.play(root, {}), 0)
                self.assertEqual(stages, ['shaders', 'shadows', 'textures', 'play'])

    def test_nup_prepare_needs_no_console_keys_and_uses_content_detection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary); game=root/'renamed.bin'; game.write_bytes(b'NUP\x01'+bytes(124))
            args=adapter.arguments(['--recomplauncher-prepare','--game',str(game)])
            with patch.object(adapter,'offline_kit',return_value=root/'kit'), \
                 patch('newsnap.maintenance.run_build_command') as run, \
                 patch.object(adapter,'select_data_dir'), \
                 patch('newsnap.home_state.verify'), \
                 patch('newsnap.maintenance.assess_runtime',return_value={'needs_rebuild':False}), \
                 patch('newsnap.launcher_settings.validate_runtime_data'):
                adapter.prepare(root,args)
            command=run.call_args.args[0]
            self.assertIn('--nup',command)
            self.assertNotIn('--keys',command)


class LauncherFoldersTests(unittest.TestCase):
    """Under RecompLauncher nothing is read or written outside {install} and {data}."""

    def launcher(self, root, **extra):
        return patch.dict(os.environ, {'RECOMPLAUNCHER':'1', 'RECOMPLAUNCHER_DATA':str(root/'recompdata'),
                                       'LOCALAPPDATA':str(root.parent/'outside-local'), **extra}, clear=True)

    def game_data(self, folder):
        for name in ('exefs/main', 'exefs/sdk', 'romfs/romfs.bin'):
            path = folder/name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(b'fixture')
        return folder

    def test_build_kits_and_generated_cache_go_to_data_only_under_the_launcher(self):
        from newsnap import build_kit
        from newsnap.generation_cache import GenerationCache
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'install'
            with self.launcher(root):
                self.assertEqual(build_kit._cache_root(), root/'recompdata/cache/build-kits')
                self.assertEqual(GenerationCache().root, (root/'recompdata/cache/generated-cache').absolute())
                self.assertIsNone(GenerationCache(environment={'RECOMPLAUNCHER':'1', 'LOCALAPPDATA':folder}).root)
            with patch.dict(os.environ, {'LOCALAPPDATA':folder}, clear=True):
                self.assertEqual(build_kit._cache_root(), Path(folder)/'NewSnapRecomp/build-kits')
                self.assertEqual(GenerationCache().root, (Path(folder)/'NewSnapRecomp/generated-cache').absolute())

    def test_no_localappdata_relocation_under_the_launcher(self):
        from newsnap.launcher_bootstrap import relocate_if_needed
        with tempfile.TemporaryDirectory() as folder, self.launcher(Path(folder)), \
             patch('newsnap.launcher_bootstrap.writable_install') as writable:
            self.assertIsNone(relocate_if_needed(Path(folder), ['--recomplauncher-prepare']))
            writable.assert_not_called()

    def test_readonly_game_folder_fails_with_a_plain_last_line(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); errors = io.StringIO()
            with self.launcher(root), patch('newsnap.install_location._can_write', return_value=False), \
                 patch.object(adapter, 'prepare') as prepare, contextlib.redirect_stderr(errors):
                self.assertEqual(adapter.main(['--recomplauncher-prepare'], root), 2)
            prepare.assert_not_called()
            self.assertIn("can't be written to", errors.getvalue().splitlines()[-1])
            self.assertFalse((root/'logs').exists())

    def test_picked_folder_outside_is_copied_in_without_probing_it(self):
        from newsnap.paths import data_dir
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'install'; root.mkdir(); source = self.game_data(Path(folder)/'outside')
            args = adapter.arguments(['--recomplauncher-prepare', '--game', str(source)])
            with self.launcher(root), \
                 patch('newsnap.data_location.is_writable_data') as probe, \
                 patch('newsnap.data_location.estimate_copy_bytes', return_value=1024), \
                 patch('newsnap.data_location.clone_readonly_data',
                       side_effect=lambda original, destination, **kw: Path(shutil.copytree(original, destination))), \
                 patch('newsnap.home_state.verify'), \
                 patch('newsnap.maintenance.assess_runtime', return_value={'needs_rebuild':False}), \
                 patch('newsnap.launcher_settings.validate_runtime_data'):
                adapter.prepare(root, args)
                self.assertTrue(data_dir(root).is_relative_to(root.resolve()))
            self.assertFalse([call for call in probe.call_args_list
                              if not Path(call.args[0]).resolve().is_relative_to(root.resolve())])

    def test_selection_outside_or_beside_the_game_folder_is_refused(self):
        from newsnap.paths import has_game_data
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'install'; root.mkdir(); self.game_data(Path(folder)/'GameData')
            with self.launcher(root):
                self.assertFalse(has_game_data(root))   # GameData beside the game's folder is not searched
            self.assertTrue(has_game_data(root))
            adapter.select_data_dir(root, Path(folder)/'GameData')
            with self.launcher(root), patch.object(adapter.subprocess, 'Popen') as process:
                with self.assertRaisesRegex(ValueError, "outside the game's folder"):
                    adapter.play(root, {})
                with self.assertRaisesRegex(ValueError, "outside the game's folder"):
                    adapter.prepare(root, adapter.arguments(['--recomplauncher-prepare']))
            process.assert_not_called()

    def test_play_temp_and_profile_locks_stay_in_data_and_are_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'install'; root.mkdir()
            temp = root/'recompdata/cache/tmp'
            with self.launcher(root, TEMP=folder, TMP=folder, TMPDIR=folder):
                with adapter._launcher_temp(root):
                    self.assertEqual(Path(tempfile.gettempdir()), temp)
                    self.assertEqual(os.environ['TEMP'], str(temp))
                    lock = adapter.settings.ProfileLock(root/'GameData/profile')
                    self.assertTrue(lock.path.is_relative_to(temp))
                    with lock:
                        self.assertTrue(lock.path.is_file())
                self.assertFalse(temp.exists())
                self.assertEqual(os.environ['TEMP'], folder)
            self.assertNotEqual(Path(tempfile.gettempdir()), temp)

    def test_setup_step_keeps_the_launchers_temp_and_removes_its_locks(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); temp = root/'.recomplauncher-tmp'; temp.mkdir()
            with self.launcher(root, TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp)):
                tempfile.tempdir = None
                try:
                    with adapter._launcher_temp(root):
                        with adapter.settings.ProfileLock(root/'GameData/profile') as lock:
                            self.assertTrue(lock.path.is_relative_to(temp))
                    self.assertFalse((temp/adapter.LOCK_FOLDER).exists())
                    self.assertFalse((root/'recompdata').exists())
                finally:
                    tempfile.tempdir = None


if __name__ == '__main__':unittest.main()
