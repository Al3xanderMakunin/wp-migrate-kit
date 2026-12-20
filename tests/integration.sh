#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

[[ $EUID == 0 ]] || { echo 'Run this isolated Docker test as root'; exit 1; }
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
scratch=$(mktemp -d /var/lib/wp-migrate-test.XXXXXXXX)
name="wpmk-${scratch##*.}"
db="$name-db"
wp="$name-wp"
volume="$name-files"
db_volume="$name-dbdata"
cleanup() {
  docker rm -fv "$wp" "$db" >/dev/null 2>&1 || true
  docker volume rm "$volume" "$db_volume" >/dev/null 2>&1 || true
  rm -rf -- "$scratch"
}
trap cleanup EXIT

docker volume create "$volume" >/dev/null
docker volume create "$db_volume" >/dev/null
target=$(docker volume inspect "$volume" --format '{{.Mountpoint}}')
if [[ ${TEST_MOUNT:-volume} == bind ]]; then
  mount="type=bind,src=$target,dst=/var/www/html/wp-content"
else
  mount="type=volume,src=$volume,dst=/var/www/html/wp-content"
fi
# These credentials are disposable test fixtures. No database port is published.
docker run -d --name "$db" --network none --mount "type=volume,src=$db_volume,dst=/var/lib/mysql" \
  -e MARIADB_ROOT_PASSWORD=fixture-only -e MARIADB_DATABASE=wordpress mariadb:11.4 >/dev/null
mkdir -p "$scratch/config"
cat > "$scratch/config/wp-config.php" <<'PHP'
<?php
define( 'WP_HOME', 'https://old.example' );
require_once ABSPATH . 'wp-settings.php';
PHP
docker create --name "$wp" --network none --mount "$mount" \
  --mount "type=bind,src=$scratch/config,dst=/var/www/html" \
  -e "WORDPRESS_DB_HOST=$db:3306" -e WORDPRESS_DB_NAME=wordpress -e WORDPRESS_TABLE_PREFIX=wp_ \
  alpine:3.22 sleep 120 >/dev/null
docker exec "$db" sh -ec '
  umask 077
  printf "[client]\nuser=root\npassword=fixture-only\n" > /tmp/wp-fixture.cnf'
db_query() { docker exec -i "$db" mariadb --defaults-file=/tmp/wp-fixture.cnf -N "$@"; }
ready=false
for _ in {1..60}; do
  # Initialization uses a temporary server. Wait for the entrypoint to exec
  # the final server before testing whether its socket accepts SQL.
  if docker exec "$db" sh -c 'test "$(cat /proc/1/comm)" = mariadbd' &&
    db_query -e 'SELECT 1' >/dev/null 2>&1; then
    ready=true
    break
  fi
  sleep 1
done
$ready || { docker logs "$db"; exit 1; }

db_query wordpress -e 'CREATE TABLE original (id INT); INSERT INTO original VALUES (7)'
printf 'original\n' > "$target/original.txt"
mkdir -p "$scratch/source/wp-content/uploads"
printf 'new\n' > "$scratch/source/wp-content/uploads/test.txt"
tar -C "$scratch/source" -czf "$scratch/files.tar.gz" wp-content
cat > "$scratch/wordpress.sql" <<'SQL'
CREATE TABLE wp_options (id INT);
CREATE TABLE wp_posts (id INT);
CREATE TABLE wp_users (id INT);
INSERT INTO wp_posts VALUES (42);
SQL
cp "$scratch/wordpress.sql" "$scratch/broken.sql"
printf 'THIS IS INVALID SQL;\n' >> "$scratch/broken.sql"
base=(--wp "$wp" --db "$db" --database wordpress --db-cnf /tmp/wp-fixture.cnf
  --prefix wp_ --state "$scratch/state" --mount /var/www/html/wp-content)
source=(--files "$scratch/files.tar.gz" --sql "$scratch/wordpress.sql")
run() {
  local action=$1
  shift
  bash "$root/dist/wp-migrate" "$action" "${base[@]}" "$@"
}

run preflight "${source[@]}"
run dry-run "${source[@]}"
[[ ! -e $scratch/state && ! -e $target/uploads ]]
[[ $(db_query wordpress -e 'SELECT id FROM original') == 7 ]]
if run apply "${source[@]}"; then echo 'Apply succeeded without --yes'; exit 1; fi
docker start "$wp" >/dev/null
if run apply "${source[@]}" --yes; then echo 'Apply succeeded with WordPress running'; exit 1; fi
docker stop -t 1 "$wp" >/dev/null
if run apply --files "$scratch/files.tar.gz" --sql "$scratch/broken.sql" --yes; then
  echo 'Broken SQL unexpectedly succeeded'
  exit 1
fi
[[ ! -e $target/uploads && $(db_query wordpress -e 'SELECT id FROM original') == 7 ]]
run apply "${source[@]}" --yes
[[ $(cat "$target/uploads/test.txt") == new ]]
[[ $(db_query wordpress -e 'SELECT id FROM wp_posts') == 42 ]]
db_query wordpress -e 'INSERT INTO wp_posts VALUES (43)'
run apply "${source[@]}" --yes
[[ $(db_query wordpress -e 'SELECT COUNT(*) FROM wp_posts') == 2 ]]
run rollback --yes
run rollback --yes
[[ ! -e $target/uploads && $(cat "$target/original.txt") == original ]]
[[ $(db_query wordpress -e 'SELECT id FROM original') == 7 ]]

# Restore a dump whose table prefix differs from the target.
cat > "$scratch/prefix.sql" <<'SQL'
CREATE TABLE old_options (option_name VARCHAR(191) UNIQUE, option_value TEXT);
CREATE TABLE old_posts (id INT PRIMARY KEY, body TEXT);
CREATE TABLE old_users (id INT PRIMARY KEY);
CREATE TABLE old_usermeta (user_id INT, meta_key VARCHAR(255), meta_value TEXT);
CREATE TABLE old_child (post_id INT, FOREIGN KEY (post_id) REFERENCES old_posts (id));
CREATE TABLE oldXother (id INT);
INSERT INTO old_options VALUES ('old_user_roles', 'current'), ('wp_user_roles', 'stale'), ('old_plugin', 'kept');
INSERT INTO old_posts VALUES (1, 'old_posts stays in text');
INSERT INTO old_child VALUES (1);
INSERT INTO old_usermeta VALUES (1, 'old_capabilities', 'admin'), (1, 'wp_capabilities', 'stale'),
  (1, 'wp_plugin', 'kept'), (1, 'nickname', 'old_name'), (1, 'oldXkey', 'kept');
SQL
cp "$scratch/prefix.sql" "$scratch/prefix-view.sql"
printf 'CREATE VIEW recent AS SELECT id FROM old_posts;\n' >> "$scratch/prefix-view.sql"
if run apply --files "$scratch/files.tar.gz" --sql "$scratch/prefix-view.sql" --yes; then
  echo 'Prefix change succeeded despite a dependent view'
  exit 1
fi
[[ ! -e $target/uploads && $(db_query wordpress -e 'SELECT id FROM original') == 7 ]]
prefixed=(--files "$scratch/files.tar.gz" --sql "$scratch/prefix.sql")
run dry-run "${prefixed[@]}" 2>&1 | grep -F 'backup old_, target wp_'
run apply "${prefixed[@]}" --yes
[[ $(db_query wordpress -e 'SHOW TABLES' | LC_ALL=C sort | paste -sd ' ') == \
  'oldXother wp_child wp_options wp_posts wp_usermeta wp_users' ]]
[[ $(db_query wordpress -e 'SELECT option_name, option_value FROM wp_options ORDER BY option_name' | paste -sd ' ') == \
  $'old_plugin\tkept wp_user_roles\tcurrent' ]]
[[ $(db_query wordpress -e 'SELECT meta_key, meta_value FROM wp_usermeta ORDER BY meta_key' | paste -sd ' ') == \
  $'nickname\told_name oldXkey\tkept wp_capabilities\tadmin wp_plugin\tkept' ]]
[[ $(db_query wordpress -e 'SELECT body FROM wp_posts JOIN wp_child ON post_id = id') == 'old_posts stays in text' ]]
if db_query wordpress -e 'INSERT INTO wp_child VALUES (2)'; then echo 'Foreign key was lost'; exit 1; fi
run apply "${prefixed[@]}" --yes 2>&1 | grep -F 'already applied'
run rollback --yes
[[ ! -e $target/uploads && $(db_query wordpress -e 'SELECT id FROM original') == 7 ]]

# Exercise the S3 branch and full UpdraftPlus restore with an AWS CLI test double.
export FIXTURE_BUCKET="$scratch/bucket"
stem=backup_2026-01-01-0000_fixture_123456789abc
mkdir -p "$FIXTURE_BUCKET" "$scratch/bin"
python3 - "$FIXTURE_BUCKET" "$stem" "$scratch/wordpress.sql" <<'PY'
import gzip
from pathlib import Path
import sys
import zipfile

bucket, stem, sql = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
with gzip.open(bucket / f"{stem}-db.gz", "wb") as stream:
    stream.write(sql.read_bytes())
for suffix, filename in (("uploads.zip", "first.txt"), ("uploads2.zip", "second.txt")):
    with zipfile.ZipFile(bucket / f"{stem}-{suffix}", "w") as archive:
        archive.writestr(f"uploads/{filename}", filename)
PY
cat > "$scratch/bin/aws" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
[[ $1 == --endpoint-url ]] || exit 2
case $2 in
  https://r2.example)
    [[ $3 == --profile && $4 == test-profile ]] || exit 2 ;;
  https://fixture.r2.cloudflarestorage.com)
    [[ $3 == --region && $4 == auto && -z ${AWS_PROFILE-}
       && ${AWS_ACCESS_KEY_ID-} == fixture-access && ${AWS_SECRET_ACCESS_KEY-} == fixture-secret
       && ${AWS_SESSION_TOKEN-} == fixture-token && -z ${AWS_SECURITY_TOKEN-} ]] || exit 2 ;;
  *) exit 2 ;;
esac
if [[ " $* " == *' s3api list-buckets '* ]]; then
  echo test-bucket
  exit 0
fi
if [[ " $* " == *' s3api list-objects-v2 --bucket=test-bucket '* ]]; then
  if [[ " $* " == *' --prefix=site/ '* ]]; then
    for file in "$FIXTURE_BUCKET"/*-db.gz; do printf 'site/%s\n' "${file##*/}"; done
  else
    printf 'site/\tNone\n'
  fi
  exit 0
fi
[[ $# == 15 && $5 == s3 && $6 == cp && $7 == s3://test-bucket/site/
   && $9 == --recursive && ${10} == --no-follow-symlinks && ${11} == --exclude
   && ${12} == '*' && ${13} == --include && ${15} == --only-show-errors ]] || exit 2
if [[ -n ${WIZARD_DOWNLOAD_LOG-} ]]; then printf "%s\n" "$7" >> "$WIZARD_DOWNLOAD_LOG"; fi
pattern=${14}
for file in "$FIXTURE_BUCKET"/$pattern; do
  cp -- "$file" "$8/"
done
SH
chmod 700 "$scratch/bin/aws"
export PATH="$scratch/bin:$PATH"
remote=(--s3 s3://test-bucket/site/ --endpoint https://r2.example --profile test-profile --set "$stem")
run dry-run "${remote[@]}"
[[ ! -e $target/uploads && $(db_query wordpress -e 'SELECT id FROM original') == 7 ]]
run apply "${remote[@]}" --yes
[[ $(cat "$target/uploads/first.txt") == first.txt && $(cat "$target/uploads/second.txt") == second.txt ]]
[[ $(db_query wordpress -e 'SELECT id FROM wp_posts') == 42 ]]
run rollback --yes
interactive=(--s3 s3://test-bucket/site/ --endpoint https://fixture.r2.cloudflarestorage.com --s3-prompt --set "$stem")
AWS_PROFILE=ignored AWS_SECURITY_TOKEN=ignored python3 "$root/tests/s3-terminal.py" \
  bash "$root/dist/wp-migrate" dry-run "${base[@]}" "${interactive[@]}"
[[ ! -e $target/uploads && $(db_query wordpress -e 'SELECT id FROM original') == 7 ]]
if setsid -w bash "$root/dist/wp-migrate" dry-run "${base[@]}" "${interactive[@]}" </dev/null; then
  echo 'Interactive S3 succeeded without a terminal'
  exit 1
fi

wizard_answers=('' '' '' '' "$scratch/state" '' ''
  2 /tmp/wp-fixture.cnf)
wizard_input() {
  local operation=$1 container
  local containers
  shift
  containers=$(docker ps -a --format '{{.Names}}')
  printf '%s\n' "$operation"
  # Move away from the first row and back to exercise both arrow keys.
  printf '\033[B\033[A'
  while IFS= read -r container; do
    [[ $container != "$wp" ]] || break
    printf '\033[B'
  done <<< "$containers"
  # Confirm the manually selected WordPress container and the suggested DB.
  printf '\n\n'
  printf '%s\n' "${wizard_answers[@]}" "$@"
}
export WIZARD_CLI="$root/dist/wp-migrate"
mkdir "$scratch/wizard-tmp"
# After the keys: bucket, folder, its sets, UpdraftPlus format, detected set, size limit.
wizard_input 1 1 https://fixture.r2.cloudflarestorage.com '' @@CREDENTIALS@@ '' '' '' 1 '' '' |
  TMPDIR="$scratch/wizard-tmp" WIZARD_DOWNLOAD_LOG="$scratch/wizard-downloads" \
  python3 "$root/tests/s3-terminal.py" --wizard bash -c 'bash <(cat "$WIZARD_CLI")'
[[ $(db_query wordpress -e 'SELECT id FROM wp_posts') == 42 ]]
[[ $(cat "$scratch/wizard-downloads") == s3://test-bucket/site/ ]]
[[ $(cat "$target/uploads/second.txt") == second.txt ]]
[[ -z $(ls -A "$scratch/wizard-tmp") ]]
[[ $(docker inspect --format '{{.State.Running}}' "$wp") == true ]]
grep -Fq "define( 'WP_HOME', 'https://new.example' );" "$scratch/config/wp-config.php"
grep -Fq "define( 'WP_SITEURL', 'https://new.example/wordpress' );" "$scratch/config/wp-config.php"
# Confirm both rollback questions with Up and keep the default No for starting.
wizard_input 2 | python3 "$root/tests/s3-terminal.py" --wizard --rollback bash "$WIZARD_CLI"
[[ $(docker inspect --format '{{.State.Running}}' "$wp") == false ]]
[[ ! -e $target/uploads && $(db_query wordpress -e 'SELECT id FROM original') == 7 ]]
echo "Integration passed ($mount)"
