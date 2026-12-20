# wp-migrate-kit

[Русская версия](README.md)

A Bash CLI for migrating WordPress to a Linux VPS running Docker Engine. It restores MySQL or MariaDB tables and `wp-content` from an UpdraftPlus or conventional backup. The backup can be local or stored in Cloudflare R2 or S3. You can migrate without SSH access to the source host.

## Interactive setup

Run this command in a root Bash session on the VPS. It downloads and runs the standalone script in one step and requires no Git installation or repository checkout.

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/Al3xanderMakunin/wp-migrate-kit/refs/heads/main/dist/wp-migrate)
```

The wizard offers migration and rollback. It lists containers and mounts and prompts for database settings, the backup source, and the backup format. It hides the database password and S3 credentials as you type. It then checks the target and runs a dry run. Before writing data, it asks for confirmation and stops WordPress if needed. After a successful operation, it offers to start WordPress. The wizard restores from the data prepared during the dry run. For S3, it prompts for credentials once per attempt, before you choose a folder, and keeps them only in memory. It removes temporary data when you exit or choose the target or source again.

After restoring and before starting WordPress, the wizard offers to update `WP_HOME` and `WP_SITEURL` in `wp-config.php`. Enter the public site URL and the WordPress installation URL. The second field defaults to the first URL. The file must be inside a writable local volume or bind-mounted directory. Rollback snapshots cover the database and `wp-content`. Restore the previous values in `wp-config.php` manually if needed.

Use the ↑ and ↓ arrow keys to select the WordPress and MariaDB or MySQL containers. Press Enter to confirm each selection. Confirmation prompts use the same menu with `Да` (Yes) and `Нет` (No). `Нет` is selected by default.

The wizard highlights a WordPress container when exactly one uses the official image. It suggests a running MariaDB or MySQL container using an official image when there is a single candidate. If `WORDPRESS_DB_HOST` is set, the container name must match that host. Press Enter to confirm the suggestion or use the arrow keys to choose another container. The wizard also suggests a verified mount for the standard `wp-content` path, the directory's UID and GID, and database settings from the WordPress environment when available. You can override these values.

If a step fails, the wizard offers to retry the relevant inputs, return to the action menu, or exit. If WordPress fails to start, you can retry starting the container. The wizard starts WordPress only after a successful migration or rollback and separate confirmation.

Prepare the target site and install dependencies as described below. For automation or manual control over individual steps, pass commands and options directly.

Before displaying the menu, the wizard checks for required commands and access to the local Docker Engine. If APT is available, it lists missing packages and installs them only after you select `Да` (Yes). It checks for AWS CLI when you select Cloudflare R2 or S3. If Docker Engine is unavailable, it tells you to start it and check access to its socket. Install dependencies beforehand when running the CLI with arguments.

## 1. Prepare the target site

1. Deploy WordPress and a separate MySQL or MariaDB container in Dokploy using **Docker Compose**. Start them at least once so the WordPress image can create the `wp-content` directory. Keep the target site's public route closed until you verify the migration. Keep a separate backup of the VPS volumes and configuration.
2. Compare PHP, WordPress, and database server versions with the source site. Find the target site's table prefix in `wp-config.php` or `WORDPRESS_TABLE_PREFIX` and pass it to `--prefix`. It may differ from the prefix in the backup, see [Table prefix](#table-prefix). Verify that WordPress uses the same schema you pass to `--database`.
3. Prepare a **dedicated schema for this WordPress site**. The migration account needs privileges to read, dump, and recreate the schema. Use a dedicated local database account with privileges scoped to that schema, for example `GRANT ALL PRIVILEGES ON wordpress.* TO 'wp_migrator'@'localhost';`. If the schema contains views, triggers, events, or stored procedures, check their privileges and `DEFINER` portability on a test copy. Verify that the application and migration accounts retain their privileges after the schema is recreated.
4. You can enter the database username and password in the wizard. It creates a temporary client configuration file inside the container and removes it on exit. When passing arguments directly, prepare a private client configuration file such as `/run/secrets/wp-migrate.cnf` with mode `0600`. The client runs inside the database container and connects over the local Unix socket.

   ```ini
   [client]
   user=wp_migrator
   password=REPLACE_ON_SERVER
   ```

Install dependencies on the VPS. This example assumes Debian or Ubuntu with Docker Engine installed.

```bash
sudo apt-get update
sudo apt-get install -y curl python3 rsync util-linux coreutils
curl -fsSL https://raw.githubusercontent.com/Al3xanderMakunin/wp-migrate-kit/main/dist/wp-migrate -o wp-migrate && bash wp-migrate --help
```

Run the CLI as root on the host running the local Docker Engine. It gets the data path from `docker inspect`. It supports standard local named volumes and bind mounts. Remote Docker, rootless Docker, user namespace remapping, network volumes, nested mounts inside `wp-content`, and Swarm require a different restore procedure.

## 2. Choose a backup source

Run the commands below in the same Bash session from the repository directory.

**UpdraftPlus.** Download all parts of one full backup set. For `backup_2026-01-01-0000_site_123456789abc-uploads2.zip`, the `--set` value is `backup_2026-01-01-0000_site_123456789abc`. The CLI supports `plugins`, `mu-plugins`, `themes`, `uploads`, `others`, and `db.gz`. Keep the original filenames and ZIP files. The CLI detects gaps in the sequence of parts. Compare the file count with UpdraftPlus, since the remaining filenames cannot reveal a missing final part or an entire missing category. Encrypted database backups, incremental sets, and extra categories such as `wpcore` require a different restore procedure. [UpdraftPlus manual restore guide](https://teamupdraft.com/docs/updraftplus/restoration/how-to/restore-manually-without-wp-admin/).

```bash
source_args=(
  --updraft /srv/backups/updraft
  --set backup_2026-01-01-0000_site_123456789abc
)
```

In the interactive wizard, enter the local backup directory. The wizard detects set names from `backup_*-db.gz` files and prompts you to confirm a single match or choose by number when it finds multiple sets.

**Conventional backup.** Use a ZIP or TAR archive (`.tar`, `.tar.gz`, `.tgz`, `.tar.bz2`, or `.tar.xz`) with a top-level `wp-content/` directory, plus a `.sql` or `.sql.gz` dump of a single schema. Export the SQL with `CREATE TABLE` statements and omit `--databases` and `USE` statements. The CLI restores only the contents of `wp-content/` from the file archive. It rejects symbolic links, special files, and duplicate files within the portion being restored. Use trusted backups because the site will execute PHP from the archive and the SQL import runs with the migration account's privileges.

```bash
source_args=(
  --files /srv/backups/site.tar.gz
  --sql /srv/backups/wordpress.sql.gz
)
```

**Cloudflare R2 / S3.** Install AWS CLI v2. The credentials need permission to read objects and, for UpdraftPlus, list the relevant prefix. Store the backup archives directly under the prefix, with no nested directories. [AWS CLI v2 installation guide](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html).

In the wizard, you do not need to type the path. After entering the endpoint, region, and credentials, use the arrow keys to choose a bucket and folder, then choose an UpdraftPlus set. The credentials need list permission. If they are limited to one bucket and cannot list buckets, enter the bucket name. If a folder cannot be read, the wizard shows the error and prompts for the full path. Backups in the bucket root and folders with spaces in their names are not supported.

With `--s3-prompt`, `dry-run` and `apply` prompt for the Access Key ID, Secret Access Key, and optional Session Token. Input is hidden. The CLI passes these credentials to AWS CLI in environment variables for the download, then continues the selected operation. Each run prompts for credentials again. The CLI automatically selects the `auto` region for standard R2 endpoints. For AWS S3, omit `--endpoint` and add a region such as `--region eu-west-1` if needed.

```bash
source_args=(
  --s3 s3://YOUR_BUCKET/site/migration/
  --endpoint https://YOUR_ACCOUNT_ID.r2.cloudflarestorage.com
  --s3-prompt
  --set backup_2026-01-01-0000_site_123456789abc
)
# For a conventional backup, replace --set with --files site.tar.gz --sql wordpress.sql.gz.
```

For automation, run `sudo aws configure --profile wp-r2` and replace `--s3-prompt` with `--profile wp-r2`.

To run a dry run in one line without cloning the repository, substitute your container names, database client configuration path, R2 endpoint, and backup set name.

```bash
(script=$(mktemp) && trap 'rm -f -- "$script"' EXIT && curl -fsSL https://raw.githubusercontent.com/Al3xanderMakunin/wp-migrate-kit/main/dist/wp-migrate -o "$script" && sudo bash "$script" dry-run --wp wordpress --db mariadb --database wordpress --db-cnf /run/secrets/wp-migrate.cnf --prefix wp_ --s3 s3://YOUR_BUCKET/site/migration/ --endpoint https://YOUR_ACCOUNT_ID.r2.cloudflarestorage.com --s3-prompt --set backup_2026-01-01-0000_site_123456789abc)
```

[Configure AWS CLI for Cloudflare R2](https://developers.cloudflare.com/r2/examples/aws/aws-cli/).

## 3. Check the target and archives

Find the container names and mounts.

```bash
sudo docker ps -a --format '{{.Names}}\t{{.Image}}'
sudo docker inspect wordpress --format '{{json .Mounts}}'
```

```bash
target_args=(
  --wp wordpress
  --db mariadb
  --database wordpress
  --db-cnf /run/secrets/wp-migrate.cnf
  --prefix wp_
  --state /var/lib/wp-migrate-kit
)
# If the volume is mounted directly at wp-content, add this option.
# target_args+=(--mount /var/www/html/wp-content)
# For a custom path, pass both --mount and --content.
# If needed, specify the actual UID and GID on the host.
# target_args+=(--uid 33 --gid 33)

sudo bash wp-migrate preflight "${target_args[@]}" "${source_args[@]}"
sudo bash wp-migrate dry-run "${target_args[@]}" "${source_args[@]}"
```

`preflight` checks the mount, database client availability, and database connection. `dry-run` downloads and extracts the backup to a temporary directory and checks paths, format, size, and expected tables. It leaves containers running and skips persistent snapshot creation and SQL import. A successful dry run checks the backup structure. Individual SQL statements may still fail against the target server.

`--max-gib` limits the combined size of extracted files and SQL and defaults to 50 GiB. Allow additional disk space for downloaded archives, current site data, the snapshot, import files, and database growth. Check the filesystems that hold the temporary directory, `--state`, and the site and database volumes. To use a separate temporary disk for a dry run, run `sudo env TMPDIR=/path/to/private/tmp bash wp-migrate dry-run …`.

### Table prefix

`--prefix` sets the target site's prefix. The CLI detects the backup's prefix from the SQL dump. If they differ, `dry-run` reports both values. After the import, `apply` renames the tables, the `<prefix>user_roles` option, and `usermeta` keys that start with the source prefix. `wp-config.php` stays unchanged, so check `--prefix` against its `$table_prefix`: WordPress cannot find the tables if they do not match.

Changing the prefix is not supported for WordPress Multisite, or for dumps with several WordPress installations when none of them uses the target prefix. If a view, trigger, routine, or event may reference the source prefix, `apply` stops and restores the snapshot. Prefixes inside plugin settings and free text stay unchanged.

## 4. Run the migration

1. Disable automatic deployments and processes that can write data, including cron jobs, workers, and queue consumers. Stop WordPress and leave the database running. Defer redeployment until migration or rollback is complete. When running the CLI directly, start WordPress manually after the operation succeeds.
2. Run `apply` in the same Bash session. The CLI first snapshots the current `wp-content` and dumps the schema. It then recreates the **entire** target schema, imports the SQL, and copies the files over the target. Files absent from the backup generally remain in place, so use a clean target for the initial migration. Manage WordPress core, configuration, the Docker environment, and Traefik settings on the target.
3. With the public route still closed, start WordPress and check the home page, login, media loading, active plugins, and HTTPS. If the domain changed, use WP-CLI in the WordPress environment to replace URLs while preserving serialized data. Start with `wp search-replace 'https://old.example' 'https://new.example' --all-tables-with-prefix --skip-columns=guid --dry-run`. Review the results, repeat the command without `--dry-run`, and check `home` and `siteurl`. Verify that your WordPress image handles Traefik's `X-Forwarded-Proto` header.
4. After verification, open the public route and re-enable background jobs. Repeating a successful `apply` is idempotent for the last backup and the same arguments. If the content fingerprint matches, the CLI leaves subsequent changes to the live site in place.

```bash
sudo docker stop wordpress
sudo bash wp-migrate apply "${target_args[@]}" "${source_args[@]}" --yes
# Start WordPress only after apply succeeds.
sudo docker start wordpress
```

## 5. Roll back

If import or copying fails after the snapshot is created, the CLI attempts to restore the previous files and database. If the process was forcibly terminated, the host restarted, or automatic rollback failed, stop WordPress and run a manual rollback. `rollback` uses the latest snapshot for the same content path, database container ID, and schema. Repeating a completed rollback produces the same result. Rollback removes files and database records created **after** the snapshot.

```bash
sudo docker stop wordpress
sudo bash wp-migrate rollback "${target_args[@]}" --yes
sudo docker start wordpress
```

Keep `--state` on local disk under a path writable only by root. Use one state directory per host. It may contain personal data, password hashes, and private files. Keep it outside the repository and any publicly accessible buckets. The CLI retains old snapshots and automatically selects only the latest one. Keep a separate VPS backup because the local snapshot depends on the host and database container remaining available. If you replace the database container, restore manually from a verified backup. Migrate multiple sites individually. For WordPress Multisite, stop after the dry run and prepare a separate procedure for changing domains, paths, and network settings.

## Tests

```bash
bash -n wp-migrate && bash -n tests/integration.sh
python3 tools/build-standalone.py --check
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
sudo bash tests/integration.sh
sudo env TEST_MOUNT=bind bash tests/integration.sh
```

The integration tests run the standalone build in Docker with temporary MariaDB 11.4 and Alpine containers. GitHub Actions checks named volumes and bind mounts. The S3 tests use a mock AWS CLI, interactive input through a pseudoterminal, and split UpdraftPlus archives. Run a dry run against the real bucket before switching traffic.
