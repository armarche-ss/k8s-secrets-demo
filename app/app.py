import os, time, logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")

APP_ENV     = os.environ.get("APP_ENV",     "not set")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "not set")
SECRET_PATH = os.environ.get("SECRET_PATH", "/mnt/secrets/mySecret")

def read_file(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return "not mounted"

while True:
    logging.info("APP_ENV=%s  DB_PASSWORD=%s  mounted_secret=%s",
                 APP_ENV, DB_PASSWORD, read_file(SECRET_PATH))
    time.sleep(30)
