@echo off
setlocal EnableExtensions
title Fog Mode - Deploy to AWS

echo ========================================================
echo   Fog Mode - One-URL AWS Serverless Deployment (SAM)
echo ========================================================
echo.

where aws >nul 2>nul
if errorlevel 1 (
    echo [MISSING] AWS CLI is not installed yet.
    echo Install it from: https://awscli.amazonaws.com/AWSCLIV2.msi
    echo After installing, reopen this script.
    pause
    exit /b 1
)

where sam >nul 2>nul
if errorlevel 1 (
    echo [MISSING] AWS SAM CLI is not installed yet.
    echo Install it from: https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html
    echo After installing, reopen this script.
    pause
    exit /b 1
)

where docker >nul 2>nul
if errorlevel 1 (
    echo [WARN] Docker not found; trying native sam build.
    set BUILD_FLAGS=
) else (
    echo [OK] Docker detected - using Linux container build for Lambda Python 3.12.
    set BUILD_FLAGS=--use-container
)

echo.
echo Checking AWS credentials...
aws sts get-caller-identity >nul 2>nul
if errorlevel 1 (
    echo [MISSING] AWS credentials are not configured yet.
    echo Run: aws configure
    echo (Enter Access Key ID, Secret Access Key, default region: ap-south-1, output: json)
    pause
    exit /b 1
)

echo [OK] AWS credentials verified.
echo.
echo [1/3] Syncing latest Passenger UI and Judge Demo HTML into backend\src\static\...
if not exist "backend\src\static" mkdir "backend\src\static"
copy /Y "backend\static\index.html" "backend\src\static\index.html" >nul
copy /Y "backend\static\advanced.html" "backend\src\static\advanced.html" >nul
if exist "backend\static\logo.png" copy /Y "backend\static\logo.png" "backend\src\static\logo.png" >nul

echo [2/3] Building AWS Lambda functions (sam build %BUILD_FLAGS%)...
sam build %BUILD_FLAGS%
if errorlevel 1 (
    echo [ERROR] sam build failed. Check Docker Desktop is running if using --use-container.
    pause
    exit /b 1
)

echo [3/3] Deploying stack to AWS (CloudFormation + API Gateway + Lambda + DynamoDB + EventBridge + Step Functions + SNS + CloudWatch)...
sam deploy --guided
if errorlevel 1 (
    echo [ERROR] sam deploy failed. Check the CloudFormation error message above.
    pause
    exit /b 1
)

echo.
echo ========================================================
echo   DONE! Open PassengerAppUrl or JudgeDemoUrl printed above.
echo   Then confirm the AWS SNS subscription email if you set AlertEmail!
echo ========================================================
pause
