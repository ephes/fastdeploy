postgres: postgres -D databases/postgres -p "${FASTDEPLOY_DEV_POSTGRES_PORT:-5432}"
uvicorn: PYTHONPATH=src PYTHONUNBUFFERED=true uvicorn deploy.entrypoints.fastapi_app:app --reload
mkdocs: mkdocs serve -a 127.0.0.1:8001
# jupyterlab: PYTHONPATH=$(pwd)/src jupyter-lab
vue: cd frontend && npm run dev
