# PyInstaller 설정. packaging\build_exe.ps1이 이 파일로 charchat-lab.exe 하나를 만든다.
# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent  # 저장소 폴더

datas = [
    (str(ROOT / "static"), "static"),
    (str(ROOT / "characters"), "characters"),
    (str(ROOT / "prompts"), "prompts"),
    (str(ROOT / "moderation_rules.json"), "."),
    (str(ROOT / "pricing.example.json"), "."),
    (str(ROOT / ".env.example"), "."),
]

# uvicorn은 이벤트 루프·프로토콜을 이름으로 불러오고, 제공사 어댑터는 처음 쓸 때 불러온다
hiddenimports = collect_submodules("uvicorn") + collect_submodules("app")

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "PyInstaller"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="charchat-lab",
    icon=str(ROOT / "packaging" / "icon.ico"),
    console=True,  # 서버 로그를 보고, 창을 닫아 끌 수 있게 콘솔을 둔다
    upx=False,
)
