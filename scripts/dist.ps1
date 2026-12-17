# Activate the Poetry venv
& ((poetry env info --path) + "\Scripts\activate.ps1")

$Env:CLCACHE_DIR = "D:\clcache"
$Env:RUYI_DIST_BUILD_DIR = "D:\build"
$Env:RUYI_DIST_CACHE_DIR = "D:\ruyi-dist-cache"

python "scripts\dist-inner.py"
