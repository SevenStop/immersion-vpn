# Build with:  pyinstaller --noconfirm packaging/immersionvpn.spec
# Makes dist/ImmersionVPN (a folder, for the installer) and dist/ImmersionVPN-Portable.exe.
import re
from pathlib import Path

root = Path(SPECPATH).parent
icon = str(root / "packaging" / "immersionvpn.ico")

analysis = Analysis(
    [str(root / "immersionvpn" / "__main__.py")],
    pathex=[str(root)],
    datas=[(str(root / "immersionvpn" / name), f"immersionvpn/{name}")
           for name in ("assets", "languages")],
    excludes=["tkinter", "pytest", "numpy", "PyQt6.QtNetwork", "PyQt6.QtTest", "PyQt6.QtPdf",
              "PyQt6.QtSvg", "PyQt6.QtOpenGL", "unittest", "pydoc", "sqlite3", "lzma", "bz2"],
)
# Parts of Qt the app never uses: software 3D, PDF, SVG, network, extra image
# formats (PNG is built in) and Qt's own translations. Less to unpack at each start.
unused = re.compile(
    r"opengl32sw|Qt6(Pdf|Svg|Network|OpenGL)|[\\/]translations[\\/]|"
    r"[\\/]plugins[\\/](imageformats|iconengines|generic|tls|networkinformation)[\\/]|"
    r"[\\/]platforms[\\/]q(minimal|offscreen|direct2d)", re.I)
analysis.binaries = [item for item in analysis.binaries if not unused.search(item[0])]
analysis.datas = [item for item in analysis.datas if not unused.search(item[0])]

code = PYZ(analysis.pure)
# Changing where the internet goes needs administrator rights, so Windows asks at the start.
options = dict(console=False, upx=False, icon=icon, uac_admin=True)
folder = EXE(code, analysis.scripts, exclude_binaries=True, name="ImmersionVPN", **options)
COLLECT(folder, analysis.binaries, analysis.datas, name="ImmersionVPN", upx=False)
# The word "Portable" in the name makes the app keep its data beside itself.
EXE(code, analysis.scripts, analysis.binaries, analysis.datas,
    name="ImmersionVPN-Portable", **options)
