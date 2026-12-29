# Test Dummy Service

ops-control retired the `test_dummy` registration on 2026-11-05. The examples below
illustrate how a service script reads its configuration and reports progress.
For supported jobs, see [service registration](deployment.md#service-registration)
and the [controller's retirement note](https://github.com/ephes/ops-control/blob/main/docs/FASTDEPLOY_PRIVILEGES.md#what-fastdeploy-is-used-for).

## Deployment Script

The test_dummy deployment script demonstrates all required FastDeploy patterns:

### Configuration Handling

```python
def main():
    # Parse command line arguments
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', help='Path to configuration file')
    args = parser.parse_args()

    # Read configuration if provided
    config = {}
    if args.config and Path(args.config).exists():
        config = read_config_file(args.config)

    # Extract service name from deploy_script path
    deploy_script = config.get('deploy_script', '')
    service_name = deploy_script.split('/')[0] if '/' in deploy_script else 'test_dummy'
```

### JSON Status Output

```python
def emit_step(name, state, message=""):
    """Emit a step report: "running" when it starts, "success" or "failure" when it ends."""
    step_data = {"name": name, "state": state}
    if message:
        step_data["message"] = message
    print(json.dumps(step_data), flush=True)

# Usage
emit_step("Initialize deployment", "success", f"Starting deployment for {service_name}")
emit_step("Install dependencies", "running", "Installing dependencies...")
emit_step("Install dependencies", "success", "All packages installed")
```

### Deployment Steps

The script simulates a realistic deployment with these steps:

1. **Validate deployment environment**
2. **Clone/update git repository**
3. **Install dependencies**
4. **Configure service**
5. **Setup systemd service**
6. **Start/restart service**
7. **Run health check**
8. **Clean up old versions**
9. **Deployment complete**

Each step reports `running` when it starts and `success` or `failure` when it finishes. A line with
any other state is dropped with a task stderr diagnostic and the deployment is recorded as failed.

### Error Handling

```python
try:
    for step in steps:
        emit_step(step, "running", f"Executing: {step}")
        time.sleep(2)  # Simulate work
        emit_step(step, "success", f"Completed: {step}")

    return 0

except Exception as e:
    emit_step("Deployment error", "failure", f"Unexpected error: {e}")
    return 1
```

## Testing

### Manual Testing

With the example services of the [Quick Start](index.md#quick-start) loaded and `just dev` running, deploy
`dummy` from the checkout with its virtual environment active:

```bash
./scripts/test_deployment.py --api-url http://localhost:8000 --username "$USER" --no-1password --service dummy
```

Always pass `--api-url`: without it the script starts the deployment on its built-in default server.

The script obtains a service token via the API. Its `--username` must be an
existing user listed in the server's `SERVICE_TOKEN_ADMIN_USERS`; other users receive 403.

This will:
1. Authenticate with FastDeploy
2. Get a service token for the service
3. Start a deployment
4. Monitor progress in real-time
5. Report final status

### Expected Output

The steps depend on the service. The retired `test_dummy` showed progress like this:

```
🚀 Deployment Progress:
==================================================
  ✅ Initialize deployment - Starting deployment for test_dummy
  ✅ Validate deployment environment - Completed: Validate deployment environment
  ✅ Clone/update git repository - Completed: Clone/update git repository
  ✅ Install dependencies - Completed: Install dependencies
  ✅ Configure service - Completed: Configure service
  ✅ Setup systemd service - Completed: Setup systemd service
  ✅ Start/restart service - Completed: Start/restart service
  ✅ Run health check - Completed: Run health check
  ✅ Clean up old versions - Completed: Clean up old versions
  ✅ Deployment complete - Completed: Deployment complete
==================================================

🎉 Deployment finished!
✅ Deployment SUCCEEDED
```

## Adapting the example

Choose step names for your job, emit a JSON record on each state change and
return a nonzero exit code when a step fails. Point the service's `deploy_script`
at the executable. See [deployment script requirements](deployment.md#deployment-script-requirements).

## Architecture Integration

### File Locations

The retired registration used this layout:

```
/home/fastdeploy/site/services/test_dummy/
├── config.json          # Service metadata for FastDeploy UI
└── deploy.py            # Deployment script (FastDeploy calls this)

/home/deploy/runners/test_dummy/
└── deploy.py            # Source deployment script

/etc/sudoers.d/fastdeploy_test_dummy  # Sudoers rules
```

### Security Model

The retired test_dummy registration followed FastDeploy's security model at that time:

1. **FastDeploy** (fastdeploy user) receives web requests
2. **Creates secure config** in `/var/tmp/` with deployment parameters
3. **Uses sudo** to execute script as `deploy` user
4. **Deploy user** runs script with restricted permissions

### Historical registration layout

The former registration kept two copies of the script in sync:

1. **Scripts deployed to both locations**:
   - Source: `/home/deploy/runners/test_dummy/deploy.py`
   - Called: `/home/fastdeploy/site/services/test_dummy/deploy.py`

2. **Config references relative path**: `"deploy_script": "deploy.py"`

3. **Proper sync maintained** between both script locations

## Configuration Options

The former Ansible role used these configuration options:

```yaml
vars:
  fd_service_name: "test_dummy"
  fd_service_description: "Custom description"
  fd_fastdeploy_root: "/home/fastdeploy/site"  # FastDeploy installation path

  # Custom deployment script (replaces default)
  fd_runner_content: |
    #!/usr/bin/env python3
    # Your custom deployment script here

  # API configuration (optional)
  fd_api_base: "http://localhost:8000"
  fd_api_token: "{{ api_token }}"

  # User configuration
  fd_deploy_user: "deploy"
  fd_fastdeploy_user: "fastdeploy"
```

## Troubleshooting

The paths and sudoers file named above belonged to the retired registration and no longer
exist on the controller. For a job registered today, follow the
[deployment troubleshooting guide](deployment.md#troubleshooting).
