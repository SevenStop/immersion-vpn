# Build with:  pyinstaller --noconfirm packaging/immersionvpn.spec
# Windows and Linux: dist/ImmersionVPN (a folder, for the installer) and one portable file.
# Mac: dist/Immersion VPN.app, with the OpenVPN that packaging/mac.sh has built.
import re
import sys
from pathlib import Path

root = Path(SPECPATH).parent
windows, mac = sys.platform == "win32", sys.platform == "darwin"
icon = str(root / ("immersionvpn/assets/immersionvpn.png" if mac else "packaging/immersionvpn.ico"))

analysis = Analysis(
    [str(root / "immersionvpn" / "__main__.py")],
    pathex=[str(root)],
    binaries=[(str(root / "build" / "openvpn"), "immersionvpn")] if mac else [],
    datas=([(str(root / "build" / "openvpn-license.txt"), "immersionvpn")] if mac else []) + [
           (str(root / "immersionvpn" / name), f"immersionvpn/{name}")
           for name in ("assets", "languages")],
    excludes=["tkinter", "pytest", "numpy", "PyQt6.QtNetwork", "PyQt6.QtTest", "PyQt6.QtPdf",
              "PyQt6.QtSvg", "PyQt6.QtOpenGL", "unittest", "pydoc", "sqlite3", "lzma", "bz2"],
)
# Parts of Qt the app never uses: software 3D, PDF, SVG, network, extra image
# formats (PNG is built in) and Qt's own translations. Less to unpack at each start.
unused = re.compile(
    r"opengl32sw|Qt6(Pdf|Svg|Network|OpenGL)|[\\/]translations[\\/]|"
    r"[\\/]plugins[\\/](imageformats|iconengines|generic|tls|networkinformation)[\\/]|"
    r"[\\/]platforms[\\/]q(minimal|offscreen|direct2d)" if windows else
    # Elsewhere Qt draws windows with some of these.
    r"Qt6?(Pdf|Svg)|/translations/|/plugins/(imageformats|iconengines|tls|networkinformation)/",
    re.I)
analysis.binaries = [item for item in analysis.binaries if not unused.search(item[0])]
analysis.datas = [item for item in analysis.datas if not unused.search(item[0])]

code = PYZ(analysis.pure)
# The app itself needs no administrator rights. What does is done by its helper; see helper.py.
options = dict(console=False, upx=False, icon=icon)
folder = EXE(code, analysis.scripts, exclude_binaries=True, name="ImmersionVPN", **options)
files = COLLECT(folder, analysis.binaries, analysis.datas, name="ImmersionVPN", upx=False)
if mac:
    version = re.search(r'__version__ = "(.+?)"',
                        (root / "immersionvpn" / "__init__.py").read_text())[1]
    BUNDLE(files, name="Immersion VPN.app", icon=icon, bundle_identifier="com.immersionvpn.app",
           version=version, info_plist={"LSMinimumSystemVersion": "12.0",
                                        "NSHighResolutionCapable": True})
else:
    # The word "Portable" in the name makes the app keep its data beside itself.
    EXE(code, analysis.scripts, analysis.binaries, analysis.datas,
        name="ImmersionVPN-Portable", **options)
