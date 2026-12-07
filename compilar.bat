@echo off
rem Transforma o PainelSam.py no PainelSam.exe (um arquivo so, nesta pasta).
rem O perfil SamPowerPlan, o plano Sam - Power e o icone vao dentro do .exe:
rem mudou o perfil-SamPowerPlan.json, compile de novo.
rem A versao fica so no PainelSam.py (VERSAO): este arquivo a copia para a ficha do .exe.
cd /d "%~dp0"
python --version >nul 2>&1
if errorlevel 1 (
  echo ERRO: o Python nao esta instalado. Baixe em https://www.python.org/downloads/
  if not "%~1"=="/semPausa" pause
  exit /b 1
)
python -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
  echo Instalando o PyInstaller, so na primeira vez...
  python -m pip install pyinstaller
  if errorlevel 1 (
    echo ERRO ao instalar o PyInstaller. Veja as ultimas linhas acima.
    if not "%~1"=="/semPausa" pause
    exit /b 1
  )
)
python "%~dp0gerar-versao.py" "%~dp0versao-gerada.txt"
if errorlevel 1 (
  echo ERRO ao ler a versao do PainelSam.py.
  if not "%~1"=="/semPausa" pause
  exit /b 1
)
echo.
echo Compilando o Painel Sam... leva 1 a 3 minutos. Nao feche esta janela.
echo.
rem Os arquivos temporarios (build e .spec) ficam na pasta build daqui, nao na TEMP.
python -m PyInstaller --noconfirm --clean --onefile --windowed --name PainelSam ^
  --workpath "%~dp0build" --specpath "%~dp0build" --distpath "%~dp0dist" ^
  --icon "%~dp0PainelSam.ico" --version-file "%~dp0versao-gerada.txt" ^
  --add-data "%~dp0PainelSam.ico;." --add-data "%~dp0plano-sam.pow;." --add-data "%~dp0perfil-SamPowerPlan.json;." PainelSam.py
if errorlevel 1 (
  echo.
  echo ERRO na compilacao. Veja as ultimas linhas acima.
  del "%~dp0versao-gerada.txt" >nul 2>&1
  if not "%~1"=="/semPausa" pause
  exit /b 1
)
del "%~dp0versao-gerada.txt" >nul 2>&1
rd /s /q "%~dp0build" >nul 2>&1
move /y "%~dp0dist\PainelSam.exe" "%~dp0PainelSam.exe" >nul
if errorlevel 1 (
  echo.
  echo O PainelSam.exe antigo esta aberto. Feche o painel e rode este arquivo de novo
  echo ^(ou pegue o novo em dist\PainelSam.exe^).
  if not "%~1"=="/semPausa" pause
  exit /b 1
)
rd /s /q "%~dp0dist" >nul 2>&1
rd /s /q "%~dp0__pycache__" >nul 2>&1
echo.
echo Pronto! Programa em PainelSam.exe (nesta pasta).
if not "%~1"=="/semPausa" pause
