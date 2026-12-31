@echo off
if "%ADO_PAT%"=="" (
    echo ADO_PAT environment variable is not set
    exit /b 1
)

set IMAGE=azureks.azurecr.io/oura/oura-sync

for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss"') do set TAG=%%i
for /f %%i in ('git rev-parse --short HEAD') do set TAG=%TAG%-%%i

docker build --secret id=artifact_feed_token,env=ADO_PAT -t %IMAGE%:%TAG% -t %IMAGE%:latest .
if errorlevel 1 exit /b 1

docker push %IMAGE%:%TAG%
if errorlevel 1 exit /b 1

docker push %IMAGE%:latest
if errorlevel 1 exit /b 1

helm upgrade oura-sync ./helm/oura-sync -f values.prod.yaml --set image.tag=%TAG% --install -n oura
if errorlevel 1 exit /b 1

echo Deployed %IMAGE%:%TAG%