@echo off
setlocal
title Installation - Livre vers Word
cd /d "%~dp0programme" || goto erreur_dossier

echo Recherche de Python...
set "PY="
for %%V in (3.12 3.13 3.14) do if not defined PY (py -%%V -c "import sys; sys.exit(sys.maxsize < 2**32)" >nul 2>&1 && set "PY=py -%%V")
if not defined PY (python -c "import sys; sys.exit(not (3,12) <= sys.version_info[:2] <= (3,14) or sys.maxsize < 2**32)" >nul 2>&1 && set "PY=python")
if not defined PY goto pas_de_python

echo Installation en cours. Cela peut prendre plusieurs minutes, ne fermez pas cette fenetre.
echo.
%PY% -m venv .venv
if errorlevel 1 goto erreur
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --only-binary :all: --no-binary antlr4-python3-runtime -r requirements.txt
if errorlevel 1 goto erreur

echo.
echo Verification...
".venv\Scripts\python.exe" -c "import onnxruntime" >nul 2>&1
if errorlevel 1 goto manque_visual
".venv\Scripts\python.exe" -c "import application, bibliotheque, rapidocr" >nul
if errorlevel 1 goto erreur

rem Raccourci sur le Bureau. S'il echoue, "2 - Livre vers Word" ouvre aussi le logiciel.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$r = (New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop') + '\Livre vers Word.lnk'); $r.TargetPath = (Resolve-Path '.venv\Scripts\pythonw.exe').Path; $r.Arguments = 'application.py'; $r.WorkingDirectory = (Get-Location).Path; $r.IconLocation = (Resolve-Path 'interface\icone.ico').Path; $r.Save()" >nul 2>&1

echo.
echo ============================================================
echo  Installation reussie !
echo  Vous pouvez fermer cette fenetre, puis double-cliquer sur
echo  "Livre vers Word", sur votre Bureau.
echo ============================================================
goto fin

:pas_de_python
echo.
echo Python n'est pas installe sur cet ordinateur.
echo Suivez l'etape 2 du fichier LISEZ-MOI, puis relancez cette installation.
goto fin

:manque_visual
echo.
echo Il manque un composant gratuit de Microsoft (Visual C++).
echo Voir "En cas de probleme" dans le fichier LISEZ-MOI, puis relancez cette installation.
goto fin

:erreur_dossier
echo Le dossier "programme" est introuvable.
echo Avez-vous bien fait clic droit, "Extraire tout" sur le fichier ZIP ?
goto fin

:erreur
echo.
echo L'installation a echoue. Verifiez la connexion Internet et relancez.
echo Si cela continue, envoyez une photo de cette fenetre a la personne qui vous aide.

:fin
echo.
pause
