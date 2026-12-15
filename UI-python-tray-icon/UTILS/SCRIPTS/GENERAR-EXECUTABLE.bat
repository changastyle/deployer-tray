@echo off
chcp 65001 >nul 2>&1
setlocal enabledelayedexpansion

REM ============================================================================
REM  GENERAR-EXECUTABLE.BAT
REM  Build completo de Deployer (Windows):
REM    pip install (requirements + pyinstaller) + PyInstaller ->
REM    OUT\Deployer.exe (tray, sin consola) y
REM    OUT\Deployer-service.exe (daemon, consola).
REM
REM  VERSIONES Y FECHA:
REM    - La version se lee del archivo VERSION en la raiz del proyecto.
REM    - La fecha del build se muestra en el resumen (YYYY-MM-DD).
REM    - Uso: GENERAR-EXECUTABLE.bat [nueva_version]
REM      Si se pasa una version (ej: 1.1.0) se actualiza VERSION antes de compilar.
REM ============================================================================

REM El .bat esta en CI-CD-LOCAL\ pero los archivos del proyecto estan arriba:
set "ROOT=%~dp0.."
set "OUT=%ROOT%\OUT"
set "DIST=%~dp0dist"
set "WORK=%~dp0build"
REM SPEC sin barra final: "%~dp0" termina en "\" y "--specpath "...\""
REM haria que argv de Windows trate \" como comilla literal, comiendose
REM el resto de los argumentos (PyInstaller quedaria sin scriptname).
set "SPEC=%~dp0."

echo.
echo ============================================================
echo   Build Deployer  -^>  OUT\
echo ============================================================
echo.

REM ---------------------------------------------------------------------------
REM 1 - VERIFICAR PYTHON Y PIP EN EL PATH:
REM ---------------------------------------------------------------------------
echo [1/6] Verificando Python y pip...
python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python no encontrado en el PATH ^(se necesita Python 3.10+^).
    if not defined CI pause
    exit /b 1
)
python -m pip --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: pip no disponible para este Python.
    if not defined CI pause
    exit /b 1
)
for /f "tokens=2" %%i in ('python --version 2^>^&1') do set "PYVER=%%i"
echo       Python !PYVER! OK

REM ---------------------------------------------------------------------------
REM 2 - VERSION (archivo VERSION) Y FECHA DEL BUILD:
REM ---------------------------------------------------------------------------
echo.
echo [2/6] Leyendo version de VERSION y fecha del build...

set "VERSION=?"
if exist "%ROOT%\VERSION" (
    for /f "usebackq delims=" %%v in ("%ROOT%\VERSION") do (
        set "VERSION=%%v"
        goto :VERSION_OK
    )
)
:VERSION_OK

REM Si se paso una version por parametro -> actualizar VERSION antes de compilar:
if not "%~1"=="" (
    echo       Actualizando version en VERSION: !VERSION! -^> %~1
    >"%ROOT%\VERSION" echo %~1
    set "VERSION=%~1"
)

for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set "FECHA=%%d"
echo       Version: !VERSION!  -  Fecha: !FECHA!

REM ---------------------------------------------------------------------------
REM 3 - MATAR PROCESOS QUE BLOQUEEN OUT\ Y LIMPIAR BUILD ANTERIOR:
REM ---------------------------------------------------------------------------
echo.
echo [3/6] Cerrando instancias previas...

taskkill /F /IM Deployer.exe >nul 2>&1
taskkill /F /IM Deployer-service.exe >nul 2>&1

timeout /t 2 /nobreak >nul 2>&1

REM Forzar borrado de los exe si siguen ahi (en dist y en out):
if exist "%DIST%\Deployer.exe" del /F /Q "%DIST%\Deployer.exe" >nul 2>&1
if exist "%DIST%\Deployer-service.exe" del /F /Q "%DIST%\Deployer-service.exe" >nul 2>&1
if exist "%OUT%\Deployer.exe" del /F /Q "%OUT%\Deployer.exe" >nul 2>&1
if exist "%OUT%\Deployer-service.exe" del /F /Q "%OUT%\Deployer-service.exe" >nul 2>&1
if exist "%DIST%\Deployer.exe" goto :NO_BORRAR
if exist "%DIST%\Deployer-service.exe" goto :NO_BORRAR
if exist "%OUT%\Deployer.exe" goto :NO_BORRAR
if exist "%OUT%\Deployer-service.exe" goto :NO_BORRAR

echo      - Limpieza completada.
echo.
goto :COMPILAR

:NO_BORRAR
echo      AVISO: algun .exe sigue bloqueado por otro proceso.
echo      Cierralo manualmente y volve a correr el script.
if not defined CI pause
exit /b 1

:COMPILAR
REM ---------------------------------------------------------------------------
REM 4 - INSTALAR DEPENDENCIAS Y COMPILAR CON PYINSTALLER:
REM ---------------------------------------------------------------------------
echo.
echo [4/6] Instalando dependencias y compilando con PyInstaller...
pushd "%~dp0"

python -m pip install --quiet -r "%ROOT%\requirements.txt" pyinstaller
if errorlevel 1 goto :ERROR_PYI

REM -p ROOT: resuelve 'UTILS.service' / 'UTILS.ghrepo.*'  (imports de la tray)
REM -p ROOT\UTILS: resuelve 'ghrepo.*' plano (imports de service.py)
REM --add-data: database.sql va dentro del bundle; config.py lo lee de _MEIPASS
REM             y persiste listener.db junto al .exe en OUT\DATABASE\.
REM             web-manager-deployer.py (web :4848) tiene guiones: no es un
REM             modulo estatico -> va como data en _MEIPASS\UTILS\ y
REM             core.start_web() lo carga por file location; index.html
REM             lo lee de _MEIPASS\WEB\.
REM --hidden-import: pystray elige backend por importlib (PyInstaller no lo ve).
echo      - Deployer.exe (tray)...
python -m PyInstaller --noconfirm --clean --onefile --windowed --name Deployer --distpath "%DIST%" --workpath "%WORK%" --specpath "%SPEC%" -p "%ROOT%" -p "%ROOT%\UTILS" --add-data "%ROOT%\DATABASE\DATABASE.sql;DATABASE" --add-data "%ROOT%\UTILS\web-manager-deployer.py;UTILS" --add-data "%ROOT%\WEB\index.html;WEB" --hidden-import=pystray._win32 "%ROOT%\deployer.py"
if errorlevel 1 goto :ERROR_PYI

echo      - Deployer-service.exe (daemon)...
python -m PyInstaller --noconfirm --clean --onefile --console --name Deployer-service --distpath "%DIST%" --workpath "%WORK%" --specpath "%SPEC%" -p "%ROOT%\UTILS" --add-data "%ROOT%\DATABASE\DATABASE.sql;DATABASE" --add-data "%ROOT%\UTILS\web-manager-deployer.py;UTILS" --add-data "%ROOT%\WEB\index.html;WEB" "%ROOT%\UTILS\service.py"
if errorlevel 1 goto :ERROR_PYI

popd
echo.
echo       Compilacion exitosa!
echo.

REM ---------------------------------------------------------------------------
REM 5 - ARMAR CARPETA OUT: exes + VERSION:
REM ---------------------------------------------------------------------------
echo [5/6] Copiando artefactos a OUT\...

if not exist "%OUT%" mkdir "%OUT%"

copy /Y "%DIST%\Deployer.exe" "%OUT%\" >nul
if errorlevel 1 goto :ERROR_COPIA
copy /Y "%DIST%\Deployer-service.exe" "%OUT%\" >nul
if errorlevel 1 goto :ERROR_COPIA
copy /Y "%ROOT%\VERSION" "%OUT%\VERSION.txt" >nul
if errorlevel 1 goto :ERROR_COPIA

echo      - OUT\Deployer.exe          (tray)
echo      - OUT\Deployer-service.exe  (daemon de sync)
echo      - OUT\VERSION.txt
echo.

REM ---------------------------------------------------------------------------
REM 6 - VERIFICAR QUE QUEDARON LOS EXE EN OUT\:
REM ---------------------------------------------------------------------------
echo [6/6] Verificando OUT\...
if not exist "%OUT%\Deployer.exe" goto :ERROR_COPIA
if not exist "%OUT%\Deployer-service.exe" goto :ERROR_COPIA

echo.
echo ============================================================
echo   BUILD COMPLETADO - OUT\
echo ============================================================
echo.
echo   Version:  !VERSION!
echo   Fecha:    !FECHA!
echo.
echo   Para ejecutar:
echo     OUT\Deployer-service.exe   (daemon: sync + descargas)
echo     OUT\Deployer.exe           (tray icon)
echo.
echo   IMPORTANTE: los datos persisten junto al exe:
echo     OUT\DATABASE\listener.db  y  OUT\CLONES\
echo   El schema SQL va empaquetado dentro de cada exe.
echo.
if not defined CI pause
exit /b 0

:ERROR_PYI
echo.
echo ============================================
echo   ERROR: pip/PyInstaller fallo.
echo   Revisa los mensajes de arriba.
echo ============================================
popd >nul 2>&1
if not defined CI pause
exit /b 1

:ERROR_COPIA
echo.
echo ============================================
echo   ERROR: no se pudieron copiar los artefactos a OUT\
echo   Revisa que CI-CD-LOCAL\dist\ tenga los exe.
echo ============================================
if not defined CI pause
exit /b 1
