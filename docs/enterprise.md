# Running Satyank on an organization's server (Enterprise mode)

In Enterprise mode one server does all the processing for a school, college or company:
judging students' code, grading written work with the local models, reading PDFs and
running the language model. Teachers and students use the Satyank desktop app, which only
shows the server's pages and keeps nothing on the computer.

For a single teacher's laptop, use the desktop app instead (Individual mode). It can open
its own classroom to students on the same network (see "Hosting a classroom" at the end).

## What you need

- Linux is recommended (Ubuntu 24.04 or Debian 12). Windows Server works too; macOS only for trying it out.
- For about 300 students coding at the same time: 16 cores, 32 GB of memory and an SSD.
  The judge uses about half the cores (`CODE_JUDGE_WORKERS`), and grading uses the rest.
- A DNS name (for example `satyank.example.edu`) and a TLS certificate for it, from your
  organization or Let's Encrypt.
- Python 3.12 or later, Node.js 20 or later (to build the interface once), and on Linux
  the `bubblewrap` package for the code sandbox.

## Install

```sh
sudo apt install python3-venv bubblewrap build-essential nodejs npm
sudo useradd --system --create-home --home-dir /srv/satyank satyank
sudo -u satyank -i
git clone <your Satyank repository> app && cd app
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
npm --prefix frontend ci && npm --prefix frontend run build
.venv/bin/python -m backend.manage runtimes install       # compilers and runtimes for the judge
.venv/bin/python -m backend.manage sandbox-selftest       # must say every probe was blocked
```

Ubuntu 24.04 and later block unprivileged user namespaces, which bubblewrap needs. Allow them with
`sudo sysctl kernel.apparmor_restrict_unprivileged_userns=0`, and make that permanent in
`/etc/sysctl.d/`. Alternatively, install an AppArmor profile for `bwrap`. If the self-test
fails, judging stays off and the coding pages say why.

Air-gapped servers: on a computer with internet access, copy the archives that
`runtimes install` downloads, then run `runtimes install --from <folder>` on the server.

## Settings (`.env` in the app folder)

```ini
SATYANK_MODE=enterprise
PUBLIC_BASE_URL=https://satyank.example.edu
# Either Satyank serves HTTPS itself ...
HOST=0.0.0.0
PORT=443
TLS_CERT_FILE=/etc/satyank/fullchain.pem
TLS_KEY_FILE=/etc/satyank/privkey.pem
# ... or a reverse proxy (nginx, Caddy, IIS) does, and Satyank listens on loopback:
# HOST=127.0.0.1
# PORT=8000
# BEHIND_PROXY=true
# FORWARDED_ALLOW_IPS=127.0.0.1
DATA_DIR=/srv/satyank/data
SQLITE_DB_PATH=/srv/satyank/data/app.db
```

`python -m backend.server --check` checks the settings. The server refuses to start in these cases:
- `PUBLIC_BASE_URL` is missing or isn't HTTPS.
- It has neither a certificate nor `BEHIND_PROXY`.
- The certificate files don't exist.

`ALLOW_INSECURE_HTTP=true` lifts the HTTPS rule, for a test on a network you trust only.

Port 443 needs root or `CAP_NET_BIND_SERVICE`; the systemd unit below grants it. Behind a
proxy, list only the proxy's address in `FORWARDED_ALLOW_IPS`. Otherwise anyone can claim
to be connecting from the server itself, which is what first-admin setup checks.

Organization sign-in (Google Workspace or Microsoft Entra) is optional. Create an OAuth
"Web application" client whose redirect URI is
`https://satyank.example.edu/auth/oidc/google/callback` (or `.../microsoft/callback`), then set:

```ini
GOOGLE_SIGNIN_CLIENT_ID=...
GOOGLE_SIGNIN_CLIENT_SECRET=...
GOOGLE_SIGNIN_DOMAIN=example.edu
MICROSOFT_SIGNIN_CLIENT_ID=...
MICROSOFT_SIGNIN_CLIENT_SECRET=...
MICROSOFT_SIGNIN_TENANT=example.edu
SIGNIN_AUTO_STUDENT_DOMAIN=students.example.edu   # optional: unknown students get an account
```

Only people already on a roster or the staff list can sign in, unless their address is in
`SIGNIN_AUTO_STUDENT_DOMAIN`.

## The first admin

```sh
.venv/bin/python -m backend.manage create-admin principal --name "A. Principal"
```

Alternatively, open `http://127.0.0.1:8000/` on the server itself while no account exists. The setup
page only works from the server. The admin then adds teachers and students under **People**, or teachers import their class
rosters.

## Run it as a service (systemd)

`/etc/systemd/system/satyank.service`:

```ini
[Unit]
Description=Satyank (Enterprise server)
After=network-online.target
Wants=network-online.target

[Service]
User=satyank
WorkingDirectory=/srv/satyank/app
ExecStart=/srv/satyank/app/.venv/bin/python -m backend.server
Restart=on-failure
# The judge's accurate mode: its own cgroup v2 subtree, so each run gets exact memory and
# CPU limits and accounting (memory.max, pids.max, cpu.stat). Without it the judge falls
# back to rlimits and a watchdog ("basic mode"), which is less exact.
Delegate=yes
# Port 443 without running as root
AmbientCapabilities=CAP_NET_BIND_SERVICE
NoNewPrivileges=true
ProtectSystem=full
PrivateTmp=true
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload && sudo systemctl enable --now satyank
journalctl -u satyank -f
```

`python -m backend.manage sandbox-selftest` prints the judge's mode: `bwrap+cgroup` is
accurate mode, `bwrap+rlimit` is basic mode. Each verdict records which mode judged it.

Satyank must run as **one process**. The judge queue, timed tests and grading batches
live in it, and SQLite has one writer. Don't run several copies against the same data.

## Behind nginx

```nginx
server {
    listen 443 ssl http2;
    server_name satyank.example.edu;
    ssl_certificate     /etc/satyank/fullchain.pem;
    ssl_certificate_key /etc/satyank/privkey.pem;
    client_max_body_size 210m;          # batch ZIP uploads
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
    }
}
```

## Trying it on your own computer, free, from any network

Without a server, a domain or changes to your router, one ordinary computer can be the school's
computer. [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel) gives it a
public `https://<computer>.<network>.ts.net` address with a valid certificate. Traffic is
decrypted on your computer, not on Tailscale's servers.

Know the limits first:
- Tailscale's free plan is for **non-commercial use**. Funnel is in beta, with a bandwidth limit
  Tailscale doesn't publish.
- The school is online only while this computer is on, awake, connected and running the command.
- Use it for a trial. For everyday use by a whole school, set up a server as described above.

1. Install [Tailscale](https://tailscale.com/download) on this computer and sign in. Teachers and
   students don't need it.
2. Build the interface if you haven't: `npm --prefix frontend ci`, then `npm --prefix frontend run build`.
3. Run `python -m backend.school`. The first time, it asks for the first admin's name and
   password. Anyone on the internet can open the sign-in page, so choose a long password.
4. If Tailscale shows a link, open it and allow Funnel. A new address can take ten minutes to work.
5. When the command prints the address, people open the Satyank app, choose **School** and type it.

Press Ctrl+C to take the school offline. Its data is in `SatyankSchool` in your home folder,
apart from your own Individual data. Installed compilers are shared. Sign-in links and the
first-admin page don't work here, because every visitor seems to come from this computer; for a
forgotten password, use `New code` under **People**.

Tailscale signs a computer out after some months unless you choose **Disable key expiry** for it in
the Tailscale admin console.

## Students who ask to join

Under **People → Join code**, an admin can turn on a code that lets students without an account
ask to join a class. The class's teacher approves each request, and only then is the account
made. **Replace with a new code** stops the old one. Each class can also turn requests off.

## Windows Server

1. Create a local user (for example `satyank`) without administrator rights. Don't run
   Satyank as LocalSystem.
2. Install Python and Node.js, then run the install steps above in that user's folder.
   The code sandbox (AppContainer) needs no extra software.
3. Run `python -m backend.server` as that user at startup. Use Task Scheduler ("Run whether
   the user is logged on or not") or a service wrapper such as NSSM or WinSW.
4. Allow the port in Windows Defender Firewall, for the domain and private profiles only.

## Backups

```sh
.venv/bin/python -m backend.manage backup --to /srv/satyank/backups --keep 14
```

Each backup is a folder containing:
- a consistent copy of the database, which is safe to take while Satyank serves;
- uploaded files;
- problems' tests;
- the search indexes.

Run it nightly, for example with a systemd timer:

```ini
# /etc/systemd/system/satyank-backup.service
[Service]
Type=oneshot
User=satyank
WorkingDirectory=/srv/satyank/app
ExecStart=/srv/satyank/app/.venv/bin/python -m backend.manage backup --to /srv/satyank/backups

# /etc/systemd/system/satyank-backup.timer
[Timer]
OnCalendar=*-*-* 02:30
Persistent=true
[Install]
WantedBy=timers.target
```

Copy the backups to another machine as well. To restore:
1. Stop Satyank.
2. Put `app.db` back at `SQLITE_DB_PATH`.
3. Put `uploads/`, `chroma/` and `bm25/` back under `DATA_DIR`, and `coding/problems/` back under `CODE_WORK_DIR`.
4. Start Satyank. It checks the indexes against the database at startup.

## The desktop app as a client

On teachers' and students' computers, install only `requirements-client.txt`; they don't need
the models or the interface build. On first start, choose **School** and type the server's
address. The app then shows the server's pages, and the account decides what each person sees.
Nothing runs or is stored on that computer. Google and Microsoft sign-in opens in the system
browser and returns to the app. To switch later, use **Your account → Use another Satyank**.

## Load test

Before a large timed test, check the server under load from another machine:

```sh
python scripts/load_test_coding.py --server https://satyank.example.edu --admin principal --students 300
```

It reports errors and the time Runs and Submits took. On the recommended hardware the
95th percentile of a Run should stay under 5 seconds.

## Hosting a classroom (Individual mode)

The desktop app on a teacher's computer can let students on the same network join it, without
a server. Under **Teaching → Host a classroom**, choose **Start hosting**. The page shows an
**address** and a **classroom code**. In their Satyank app, students choose **Individual**, then
**I'm a student**, and type both once. On that connection:

- only student pages exist;
- teacher accounts can't sign in;
- the teacher's own materials and settings can't be reached.

The connection is always HTTPS, with a certificate the teacher's computer makes. The
classroom code is derived from that certificate's key, so the student's app connects only to
the teacher's own computer. The code stays the same when the address changes. It is kept with
the data folder, in `classroom/`.

Windows asks once whether to allow Satyank on private networks. Students can connect only
while the computer is hosting. If port 8443 is taken, choose another on the page; the address
then includes it.
