import os, sys, subprocess, datetime as dt

# self-check: make sure the needed packages are installed
for pkg, mod in [("mediacloud", "mediacloud"), ("python-dotenv", "dotenv"), ("tqdm", "tqdm")]:
    try:
        __import__(mod)
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-U", pkg])

from dotenv import load_dotenv
from tqdm import tqdm
import mediacloud.api

load_dotenv()
key = os.getenv("MC_API_KEY")
if not key:
    sys.exit("No MC_API_KEY found in your .env file.")

COLLECTION = [34412234]  # United States - National

api = mediacloud.api.SearchApi(key)
end = dt.date.today()
start = end - dt.timedelta(days=7)

with tqdm(total=2, desc="Testing Media Cloud") as bar:
    count = api.story_count("election", start, end, collection_ids=COLLECTION)
    bar.update(1)
    stories, _ = api.story_list("election", start, end, collection_ids=COLLECTION)
    bar.update(1)

print("Stories matching 'election' in the last 7 days:", count)
for s in stories[:5]:
    print("-", s.get("title"))