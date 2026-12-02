# NExUS Deployment Guide: Vercel + Neon

NExUS is a Django application. In production it runs as:

| Piece | Runs on | Notes |
| --- | --- | --- |
| Django (requests, admin, uploads) | **Vercel** serverless Python function (`api/index.py`) | one function, up to 60 s per request |
| Static files (`/static/…`) | **Vercel** CDN | served from the build output `public/static`, never from Django |
| Database | **Neon** PostgreSQL | pooled connection string (`-pooler`) |
| Uploaded media | **Vercel Blob** | public CDN URLs; optional S3-compatible alternative |

Everything that used to require a Render web service (Gunicorn, a persistent
filesystem, the Render Blueprint) is described below. `render.yaml` and
`build.sh` no longer exist: the build lives in `scripts/vercel_build.sh`, which
Vercel runs on every deploy and CI runs on every push.

---

## 0. Quick start (10 minutes)

1. Create a Neon project → copy the **pooled** connection string.
2. Create a Vercel project from this repository (framework preset: **Other**).
3. In the Vercel project, add the environment variables from section 4 —
   `SECRET_KEY`, `DATABASE_URL`, `DATABASE_URL_UNPOOLED`,
   `BLOB_STORE_ID` (or `BLOB_READ_WRITE_TOKEN`), `ALLOWED_HOSTS`.
4. Deploy. The build installs dependencies, builds the frontend, collects
   static files, runs migrations and creates the first admin.
5. Open `https://<project>.vercel.app/healthz/` → `{"status": "ok", …}`.
6. Sign in at `/login/` and upload one file to prove the Blob store works.

Until step 3 is done the build stops at its configuration check, on purpose,
with the two things that are missing rather than a 500 on the first request:

```
?: (nexus.E001) DATABASE_URL is not set, so the app is using a local SQLite file. …
?: (nexus.E003) Uploads are configured for the local filesystem on a serverless
    deployment, where /tmp is discarded. Connect a Vercel Blob store …
```

Add the variables in the dashboard and redeploy (Deployments → ⋯ → Redeploy).

---

## 1. Create the Neon database

1. Sign in at <https://console.neon.tech> → **New project**.
   - Choose the region closest to your Vercel function (see section 8);
     `ap-southeast-1` (Singapore) is the closest to Philippine users.
   - Keep the default database name (`neondb`) or create `nexus`.
2. Open **Connect** and copy **two** connection strings:
   - **Pooled connection** → `DATABASE_URL`
     `postgresql://USER:PASSWORD@ep-xxx-pooler.<region>.aws.neon.tech/neondb?sslmode=require`
   - **Direct connection** → `DATABASE_URL_UNPOOLED` (used only by migrations)

Why both: Vercel opens a new database connection per invocation, so the
application must use Neon's pooler (PgBouncer). PgBouncer in transaction mode
cannot run some DDL reliably, so the build step applies migrations through the
direct URL. `conf/db.py` documents the rest (TLS, statement timeout, named
cursors) and `manage.py check` reports a direct URL used on serverless.

> Neon's free tier suspends an idle branch and resumes it on the next request.
> The first request after a pause can take a second or two; that is cold start,
> not a broken deployment.

---

## 2. Create the Vercel project

1. Push this repository to GitHub.
2. <https://vercel.com/new> → **Import** the repository.
3. **Framework preset**: *Other* (Django is not a preset; `vercel.json` owns the
   build).
4. **Root directory**: the repository root.
5. Do **not** set a build command or output directory in the dashboard —
   `vercel.json` already declares:
   - `installCommand`: `bash scripts/vercel_install.sh`
   - `buildCommand`: `bash scripts/vercel_build.sh`
   - `outputDirectory`: `public`
   - `api/index.py` as the Python function, with `maxDuration` 60 and the
     project + collected static files in its bundle (the interpreter version
     comes from `.python-version`, which must name a **minor** version such as
     `3.12` — an exact patch Vercel's uv does not have fails the function build
     with `No interpreter found`; Vercel also rejects a `runtime` key here)
   - a rewrite that sends every non-`/static/` request to the function
6. Add the environment variables below, then **Deploy**.

### Preview deployments

Every pull request gets its own URL (`VERCEL_URL`). `conf/settings.py` trusts
`VERCEL_URL`, `VERCEL_BRANCH_URL` and `VERCEL_PROJECT_PRODUCTION_URL`
automatically, so previews work without a wildcard `ALLOWED_HOSTS`.

Preview deployments share the production database unless you add
`DATABASE_URL` scoped to *Preview only* pointing at a Neon branch. For anything
that writes data, create a Neon branch per preview environment.

---

## 3. Create the Vercel Blob store

1. Vercel project → **Storage** → **Create** → **Blob**.
2. Name it (e.g. `nexus-media`) and connect it to the project, ticking
   **Production** and **Preview**.

Connecting the store is all that is required. The dashboard injects
`BLOB_STORE_ID` (plus `BLOB_WEBHOOK_PUBLIC_KEY`) and Vercel signs each upload
with the invocation's short-lived OIDC identity token, so no long-lived secret
lives in the project: `conf/oidc.py` reads the `x-vercel-oidc-token` header and
`conf/blob_storage.py` sends it as the bearer credential with
`x-vercel-blob-store-id`.

An older connection that injects `BLOB_READ_WRITE_TOKEN`
(`vercel_blob_rw_<store>_<secret>`) keeps working unchanged; when both are
present the token wins, and `check_file_storage` prints which one is in use. The
store must be connected to the environment you deploy to — a store connected to
Preview only leaves Production with no credential, which fails the build with
`nexus.E003`.

The backend is `conf/blob_storage.py`: a small Django `Storage` implementation
that talks to Vercel's REST API with `urllib`, so no extra Python dependency
(boto3) ships to production. Every upload gets a random suffix, so files are
immutable and cacheable.

### Public or private reads (`BLOB_ACCESS`)

A Blob store answers a read one of two ways, and the site has to match it:

| `BLOB_ACCESS` | Host the store accepts reads on | `MEDIA_URL` | Who serves a photo |
| --- | --- | --- | --- |
| `public` (the dashboard default) | `https://<store-id>.public.blob.vercel-storage.com/…` | that URL | Vercel's edge, straight from the store |
| `private` | `https://<store-id>.private.blob.vercel-storage.com/…` — **only** with `authorization: Bearer <token>` | `/media/…` | This application, via `conf/media_views.py` |

With `BLOB_ACCESS=private` the store rejects an anonymous `GET` with 401/403, so
pointing `MEDIA_URL` at it would render `<img>` tags that never load — the
visitor sees the alt text or, on the home page, a person's name where their
photo belongs. NExUS therefore keeps `MEDIA_URL=/media/` and streams the file
itself: `conf/media_views.py` looks the path up in the configured storage, which
downloads it from the private host with the request's bearer credential, and
returns it as an inline `FileResponse` with a long cache header. A missing or
malformed path is a 404, never a 500 and never a peek at the server's
filesystem.

`BLOB_ACCESS` is read at deploy time from the same env vars the store injects,
so setting it in the Vercel dashboard (Production **and** Preview) is all that
is required — no code change and no re-migration. `check_file_storage` prints
the access mode it resolved and who serves media:

```text
access:       private
served by:    this application (a private store refuses anonymous reads)
```

Because a private store costs one extra function invocation per image, keep
photos small: `accounts/image_processing.py` normalises every personnel photo
to a JPEG no longer than 800 px on its longest edge, which is also what keeps a
phone's 12 MB original inside Vercel's 4.5 MB request limit.

Verify the store from your machine (it reads the same env vars):

```bash
python manage.py check_file_storage            # live write/read/delete
python manage.py check_file_storage --config-only   # settings only, no network
```

### S3-compatible alternative

If you prefer AWS S3, Cloudflare R2, Backblaze B2 or MinIO:

```bash
pip install "django-storages[s3]"
```

```dotenv
MEDIA_STORAGE_BACKEND=s3
S3_BUCKET=nexus-media
S3_ACCESS_KEY_ID=…
S3_SECRET_ACCESS_KEY=…
S3_REGION_NAME=ap-southeast-1
S3_ENDPOINT_URL=https://s3.ap-southeast-1.amazonaws.com   # omit for AWS default
S3_ADDRESSING_STYLE=virtual                               # path for most providers
S3_PUBLIC_URL=https://cdn.example.org/nexus-media
```

`django-storages`/`boto3` are **not** in `requirements.txt` on purpose: a Vercel
deployment that only uses Blob should not carry them. Install the extra in the
build environment (add it to `requirements.txt` if you choose S3 permanently).

---

## 4. Environment variables

| Variable | Required | Example / notes |
| --- | --- | --- |
| `SECRET_KEY` | yes | `python -c "import secrets; print(secrets.token_urlsafe(64))"` |
| `DEBUG` | no | leave unset (defaults to `False`); `True` fails the deployment check |
| `ALLOWED_HOSTS` | recommended | `your-domain.com,www.your-domain.com`; Vercel hostnames are added automatically |
| `CSRF_TRUSTED_ORIGINS` | recommended | `https://your-domain.com,https://www.your-domain.com` |
| `DATABASE_URL` | yes | Neon **pooled** connection string |
| `DATABASE_URL_UNPOOLED` | recommended | Neon direct string, used by migrations only |
| `BLOB_STORE_ID` | yes* | set by connecting a Blob store to the project (OIDC); the modern default |
| `BLOB_READ_WRITE_TOKEN` | yes* | older connections only; either this or `BLOB_STORE_ID`, plus (*or the `S3_*` set) |
| `BLOB_ACCESS` | no | `public` (default) or `private`; must match how the store answers reads (section 3) |
| `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | for email | Gmail app password, SMTP defaults to Gmail |
| `DEFAULT_FROM_EMAIL` | no | `NExUS System <office@example.com>` |
| `IDLE_TIMEOUT_SECONDS` | no | default `600` (also drives the browser timer) |
| `MAX_UPLOAD_BYTES` | no | default `4194304` (4 MB); keep below Vercel's 4.5 MB body limit |
| `DATABASE_CONN_MAX_AGE` | no | default `0` on Vercel (correct for serverless) |
| `DATABASE_STATEMENT_TIMEOUT_MS` | no | default `30000`; keep below the function timeout |
| `RUN_MIGRATIONS` | no | `0` skips migrations during the build (see section 6) |
| `DJANGO_SUPERUSER_USERNAME` / `_EMAIL` / `_PASSWORD` | first deploy only | creates the first admin; remove the password afterwards |

`SECURE_SSL_REDIRECT` defaults to `True` on Vercel because the platform sets
`X-Forwarded-Proto`; there is no HTTP-only phase to worry about.

---

## 5. What the build does

`scripts/vercel_build.sh` (also run by CI, job `vercel-build`):

1. deletes stale `__pycache__`/`.pyc` files (a cached build can otherwise run an
   old module),
2. `npm run build --prefix frontend` → Vite bundle + Tailwind CSS + vendor files,
3. `python manage.py collectstatic --noinput`,
4. copies `staticfiles/` to `public/static/` so the CDN serves `/static/…`,
5. `python manage.py check` — deployment errors (missing `DATABASE_URL`, an
   unusable Blob store, `DEBUG=True`, the development `SECRET_KEY`) fail the
   build instead of the first request,
6. `python manage.py migrate --noinput` against `DATABASE_URL_UNPOOLED`,
7. `python manage.py bootstrap_admin` (no-op unless `DJANGO_SUPERUSER_*` is set),
8. `python manage.py check_file_storage --config-only` (reported, never fatal).

The function itself is `api/index.py`:

```python
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "conf.settings")
from conf.wsgi import application
app = application
```

---

## 6. Migrations and schema changes

Migrations run during the build so a deploy never serves code newer than the
schema. When you need full control:

```bash
# Skip the build-time migration for this deploy
vercel env add RUN_MIGRATIONS production   # value: 0

# Apply them from your machine against Neon
vercel env pull .env.production
DATABASE_URL="$(grep '^DATABASE_URL_UNPOOLED=' .env.production | cut -d= -f2-)" \
  python manage.py migrate
```

Migrations are not automatically reversible. Take a Neon branch or snapshot
before destructive schema work (`Neon → Branches → Create branch`), and check the
SQL with `python manage.py sqlmigrate <app> <number>` first.

### Copying the data over from Supabase

`migrate` builds the schema; it does not carry a single row. The old Supabase
database is imported separately, once, with `import_supabase`. It runs from a
machine that can reach both databases (not from Vercel, and never from the
build step).

```bash
# 1. Schema first. `--clear-tables` truncates it again below, but a missing
#    table or column is an error rather than a silent loss of rows.
DATABASE_URL="$(grep '^DATABASE_URL_UNPOOLED=' .env.production | cut -d= -f2-)" \
  python manage.py migrate

# 2. Look before writing: prints every table, its row count and the warnings.
export SUPABASE_DB_URL="postgresql://postgres:PASSWORD@db.<ref>.supabase.co:5432/postgres"
python manage.py import_supabase --plan

# 3. Copy the rows, keeping every primary key, then the uploaded files.
export SUPABASE_STORAGE_URL="https://<ref>.supabase.co"
export SUPABASE_STORAGE_BUCKET=media          # if the file columns hold bare names
python manage.py import_supabase --clear-tables --with-media
```

What the command guarantees, and why:

- **Primary keys are kept.** Foreign keys, review history and the file
  references in text columns keep pointing at the same rows. New ids are never
  invented, so a child row cannot quietly attach itself to a different parent.
- **A populated target is refused.** Step 1 already ran the migrations and the
  build creates the first admin, so the target has rows. Pass `--clear-tables`
  (empty the copied tables first — right after a fresh `migrate`) or `--merge`
  (keep them and copy only what does not collide). Without one of them the
  command stops instead of guessing.
- **Parents arrive first.** Tables are ordered by their foreign keys; rows whose
  parent is missing are retried after the rest of the table, which also covers
  circular keys and self-referencing trees.
- **Nothing on the Supabase side is written.** Every statement there is a
  `SELECT`.
- **A bad row does not lose a page.** Each batch is its own transaction; a batch
  that fails is retried row by row, and a row that is still wrong is printed
  with its primary key. Re-running with `--merge` continues where the run
  stopped, because a copied id is skipped instead of duplicated.
- **Ids keep incrementing.** After each table the id sequence is moved past the
  highest copied id; without that the first new record would collide with the
  imported data.

The files are the second half of the migration. A `FileField` value is only a
name or a URL, so the bytes have to be re-uploaded to the store this deployment
uses (Vercel Blob):

- `--with-media` downloads each referenced object from Supabase Storage and
  stores it under the same name, so the database needs no change.
- A backend that can only rename (Blob appends a random suffix when asked, S3
  refuses to overwrite) is handled by writing the new name back into the column.
- `SUPABASE_SERVICE_KEY` is only needed for a private bucket. Without
  `SUPABASE_STORAGE_URL` or `--source-media-dir` the command says so instead of
  copying rows whose files would 404 afterwards.

#### Moving to Neon when nothing can reach Neon

The 2026 move ran with one constraint the command above cannot satisfy on its
own: the machine driving the migration could reach neither Supabase nor Neon.
Rather than have a person run SQL by hand, each half went over the transport
that already existed for it.  The result is reproducible, and worth knowing
because it is the pattern to reuse:

1. **Rows went server-to-server.** Supabase's database can dial out, so
   `postgres_fdw` on the Supabase side imported the eleven empty Neon tables
   into a `neon_stage` schema and a single transaction wrote them across:
   `INSERT INTO neon_stage.<table> SELECT * FROM <table>`.  Neon's foreign keys
   are `DEFERRABLE INITIALLY DEFERRED`, so one transaction carried a whole
   relation graph regardless of order.  `setval(pg_get_serial_sequence(...))`
   then moved each sequence past the copied ids.
2. **Files went through the build.** A media store signs writes with the
   deployer's credentials, which only exist inside a Vercel build, so
   `deploy/supabase-media.json` names the objects and
   `manage.py import_media_manifest` stores them, rewriting a column when the
   store renames the object.  `scripts/vercel_build.sh` runs it on every deploy;
   files already present are skipped, so it costs nothing after the first run.

Verify from either side with the same comparison, which must report zero rows
in both directions:

```sql
SELECT count(*) FROM (
  (SELECT * FROM auth_user EXCEPT SELECT * FROM neon_stage.auth_user)
  UNION ALL
  (SELECT * FROM neon_stage.auth_user EXCEPT SELECT * FROM auth_user)
) AS differing;
```

Two Supabase tables have no model on this side and are never copied:
`details_homesdg` repeats `details_sustainabledevelopmentgoal` row for row, and
`details_servicesectioncopy` is the copy that migration 0058 turns into editable
Services blocks.  `import_supabase` names the migration that owns the second
instead of asking for a blind `--skip`.

#### When the two schemas disagree

A Supabase database that predates several migrations will fail the pre-flight
check with a message like:

```
proposals_proposal needs campus, college, department, current_step, ... ,
    which Supabase has no value for (NOT NULL on the target, no default)
```

That is the most likely first outcome, and it is deliberate: those columns are
`NOT NULL` on Neon, the Supabase rows have no value for them, and inventing a
value would make the copy look successful while producing unusable proposals.
Nothing is written until every such table is resolved. Pick one:

```sql
-- 1. Give the column a default on Neon (keeps NOT NULL, works for status flags)
ALTER TABLE proposals_proposal ALTER COLUMN status SET DEFAULT 'DRAFT';

-- 2. Or relax it, if the application already tolerates an empty value
ALTER TABLE proposals_proposal ALTER COLUMN campus DROP NOT NULL;

-- 3. Or copy everything else now and handle those tables by hand later
python manage.py import_supabase --clear-tables --skip-blocked
```

Option 3 is the normal route for a database whose schema moved a lot: accounts,
campuses, colleges, departments and templates copy cleanly, and the handful of
tables with new required fields get reviewed by hand. Use `--skip <table>` for
an individual table instead of `--skip-blocked`.

Afterwards verify with `python manage.py import_supabase --plan` (every table
should report zero new rows), `curl -s https://<project>.vercel.app/healthz/`,
sign in with an imported account, and open one proposal attachment. Then remove
`SUPABASE_*` from your shell and from the Vercel project.

Useful switches: `--only <table>` / `--skip <table>` for a single table,
`--batch-size` for very large tables, `--overwrite-media` to re-upload files
that already exist, and `--media-only` to retry just the files. `django_migrations`
and `django_session` are always skipped: the first describes Neon's own history,
the second would be rejected by the new deployment's session keys.

---

## 7. Verify a deployment

```bash
curl -s https://your-domain.com/healthz/ | python -m json.tool
# {"status": "ok", "database": {"ok": true, …}, "storage": {"provider": "vercel", …}}
```

`/healthz/` returns `503` when Postgres is unreachable or the media store is
misconfigured, which is exactly what a Vercel uptime check should alert on.

Then, in the browser:

1. `/login/` — the first admin created by `bootstrap_admin`.
2. Admin → **Template Library** → upload a `.docx` (proves Blob writes).
3. Open the uploaded file (proves public Blob reads).
4. Check the console/logs for exceptions:
   `vercel logs https://your-domain.com --follow` (or the dashboard's Logs tab).
5. Register a test account (proves email if SMTP is configured).

---

## 8. Limits, performance and operations

- **Request body: 4.5 MB.** Vercel rejects larger bodies before Django runs.
  `MAX_UPLOAD_BYTES` (4 MB) enforces the same ceiling in-app so the uploader
  sees a message instead of a reset connection.
- **60 s per request** (`maxDuration`). Long report generation (DOCX/XLSX/PDF)
  must stay below it; `DATABASE_STATEMENT_TIMEOUT_MS` keeps a slow query from
  occupying the whole budget.
- **Function region.** Vercel defaults to `iad1` (US East). For Philippine
  users and a Neon `ap-southeast-1` database, set the project's function region
  to `sin1` (Project → Settings → Functions) so app→database latency stays low.
- **Neon connections.** The pooler plus `CONN_MAX_AGE=0` keeps one connection
  per invocation. If you see `too many connections`, confirm `DATABASE_URL`
  contains `-pooler` (`manage.py check` warns otherwise).
- **Cold starts.** The first request after idle loads Django and its imports
  (~1 s). Static files are on the CDN and never hit the function.
- **Backups.** Neon keeps point-in-time restore per branch; Blob files are
  content-addressed and immutable. Export the database before big migrations.
- **Secrets.** Rotate `SECRET_KEY` by setting a new value and redeploying (all
  sessions are invalidated, which is the point). Rotate the Blob token in
  Vercel → Storage → Blob and redeploy.

---

## 9. Local development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pip install -r requirements-quality.txt     # optional: quality gate
cp .env.example .env                        # set DEBUG=True
npm ci --prefix frontend && npm run dev --prefix frontend   # optional hot reload
python manage.py migrate
python manage.py runserver
```

With no `DATABASE_URL` the project uses `db.sqlite3`; with neither
`BLOB_STORE_ID` nor `BLOB_READ_WRITE_TOKEN` uploads go to `media/`. Both are
development conveniences — `manage.py check` warns that they are not a
deployment. A local OIDC token is only issued inside Vercel, so ordinary
development needs the token form (or local disk).

---

## 10. Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| Build fails with `nexus.E001` | `DATABASE_URL` is unset. Add the Neon pooled string (Production scope). |
| Build fails with `nexus.E003` | No Blob store/S3 configured on a serverless build. Connect Blob and redeploy. |
| Build fails with `nexus.E004` / `nexus.E005` | `SECRET_KEY` is the development default / `DEBUG=True`. Fix the env var. |
| `/healthz/` → `503`, `database.ok=false` | Neon unreachable or the password is URL-encoded twice. Re-copy the connection string; `%40` is `@`. |
| `too many connections` | `DATABASE_URL` uses the direct host. Copy the `-pooler` string. |
| Uploads fail, `check_file_storage` says `HTTP 401/403` | The credential does not belong to this store, or the store is not connected to this environment. Reconnect it (Storage → Blob → **Connect Project**, Production + Preview) and redeploy, or re-copy `BLOB_READ_WRITE_TOKEN`. |
| Uploads fail with “no x-vercel-oidc-token was available” | The store was connected to another environment, or the request did not come through Vercel. Connect the store to this environment and redeploy. |
| Upload succeeds but images 404 — a personnel card shows the person's name where the photo belongs | `BLOB_ACCESS` disagrees with the store. A private store rejects anonymous reads, so `MEDIA_URL` must stay `/media/` and stream through the app. Set `BLOB_ACCESS=private` (Production **and** Preview) and redeploy; `python manage.py check_file_storage --config-only` prints the mode it resolved. |
| Upload succeeds but links 404 | `BLOB_PUBLIC_BASE_URL` points somewhere else. Leave the variable unset to derive the URL from the store id and access mode. |
| `/media/…` is a 404 although `check_file_storage` finds the file | The app is not serving media because the store looks public. Check `BLOB_ACCESS`; the storage report's `served by:` line says who answers a read. |
| `/static/…` 404 | `collectstatic`/`public/static` did not run. Check the build log for the `==> Publishing static files` step. |
| Login POST returns 403 (CSRF) | `CSRF_TRUSTED_ORIGINS` misses the scheme/host. Vercel's own hostnames are added automatically; custom domains are not. |
| Admin CSS missing | The function bundle is missing `staticfiles/**`; check `includeFiles` in `vercel.json`. |
| 504 on report generation | The request exceeded 60 s. Reduce the document size or move generation to a background task. |

---

## 11. Self-hosting instead of Vercel

`deploy/hostinger/` still contains a Gunicorn + systemd + Nginx recipe for a VPS.
It uses the same settings module, so it needs the same `DATABASE_URL` and
`BLOB_READ_WRITE_TOKEN` (a VPS has no Vercel OIDC issuer, so use the token form
or `S3_*`) and passes the same `manage.py check` deployment checks.
