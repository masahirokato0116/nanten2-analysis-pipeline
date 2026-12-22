import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from astropy.io import fits

import acrux_v52_release as release


class ReleaseTests(unittest.TestCase):
    def test_numeric_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.fits", Path(tmp) / "b.fits"

            def write(path, spectrum=1., pixel=np.nan, flag=False, freq=100.):
                image = fits.PrimaryHDU(np.array([[[pixel, 2]]]))
                image.header["CRVAL1"] = freq
                image.header["DATE"] = path.name
                table = fits.BinTableHDU.from_columns([
                    fits.Column(name="DATA", format="2D", array=[[spectrum, np.nan]]),
                    fits.Column(name="FLAG", format="L", array=[flag]),
                ])
                fits.HDUList([image, table]).writeto(path, overwrite=True)
            write(a)
            write(b)
            release.compare_fits(a, b)
            for kwargs in (dict(spectrum=1.00000001), dict(pixel=1.), dict(flag=True), dict(freq=101.)):
                write(b, **kwargs)
                with self.assertRaises(RuntimeError):
                    release.compare_fits(a, b)

    def test_only_otf_provstep_dsec_can_differ(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = (Path(tmp) / f"test-otf-cube-{i}.fits" for i in (1, 2))

            def write(path, seconds, ext="PROVSTEP", n=1):
                hdu = fits.BinTableHDU.from_columns([
                    fits.Column(name="DSEC", format="D", array=[seconds]),
                    fits.Column(name="COUNT", format="J", array=[n]),
                ], name=ext)
                fits.HDUList([fits.PrimaryHDU(np.ones((2, 3, 4))), hdu]).writeto(path, overwrite=True)
            write(a, 1.)
            write(b, 2.)
            release.compare_fits(a, b)
            write(b, 2., n=2)
            with self.assertRaisesRegex(RuntimeError, "COUNT"):
                release.compare_fits(a, b)
            write(b, np.nan)
            with self.assertRaisesRegex(RuntimeError, "DSEC"):
                release.compare_fits(a, b)
            write(a, 1., "SINGLE DISH")
            write(b, 2., "SINGLE DISH")
            with self.assertRaisesRegex(RuntimeError, "DSEC"):
                release.compare_fits(a, b)

    def test_switch_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            run = base / "nanten2_pipeline_archive/test"
            stable, pre = base / "stable", base / "pre"
            for dest, version in [(stable, release.V51), (pre, release.DEV), (run / "v51", release.V51)]:
                folder = dest / "scripts"
                folder.mkdir(parents=True)
                for name in release.CHANGES:
                    (folder / name).write_text(f'PIPELINE_ENTRY_REVISION = "{version}"')
            state = dict(stable=release.fingerprint(stable), pre=release.fingerprint(pre), work=tmp)
            with (patch.multiple(release, BASE=base, STABLE=stable, PRE=pre),
                  patch.object(release, "verify"), patch.object(release, "compare"),
                  patch.object(release.subprocess, "run"), patch.object(release, "check") as check):
                with self.assertRaises(FileNotFoundError):
                    release.switch(run, False)
                (run / "passed.json").write_text(json.dumps(state))
                check.side_effect = RuntimeError("check failed")
                with self.assertRaises(RuntimeError):
                    release.switch(run, False)
                self.assertEqual(release.fingerprint(stable), state["stable"])
                check.side_effect = None
                release.switch(run, False)
                self.assertEqual(release.revision(stable / "scripts"), release.V52)
                release.switch(run, True)
                self.assertEqual(release.fingerprint(stable), state["stable"])
                self.assertEqual(release.fingerprint(pre), state["pre"])
