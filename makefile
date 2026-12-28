.PHONY: run images-gc db-upgrade

run:
	./.venv/bin/python3 app.py

images-gc:
	./.venv/bin/flask --app app images-gc

db-upgrade:
	./.venv/bin/flask --app app db upgrade
