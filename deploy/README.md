# Deploying the nightly run

The image is built by GitHub Actions and published to `ghcr.io/joelhaasnoot/netex-nl-validator`
for linux/amd64 and linux/arm64. The server only pulls and runs it.

## Docker + systemd timer (how the live copy runs)

A systemd timer running the container's `once` mode beats a long-lived container here: nothing
idles between runs, the logs land in the journal, a reboot cannot lose the schedule, and
`Persistent=true` catches up on a missed night.

```bash
# uid 10001 is the unprivileged user inside the image; nginx only needs to read (755).
sudo mkdir -p /var/www/netex.waarisdetrein.nl && sudo chown 10001:10001 /var/www/netex.waarisdetrein.nl
./deploy/install-on-server.sh          # pulls the image, installs the user timer, enables linger

systemctl --user start netex-nl-validator.service  # run once now
journalctl --user -u netex-nl-validator -f         # watch it
systemctl --user list-timers netex-nl-validator\*  # when it next fires
```

The run mirrors what NDOV publishes and removes what it no longer publishes, so the corpus is
exactly the live set; the journal line `[prune] N no longer published` says how many went.

Reports appear in `/var/www/netex.waarisdetrein.nl/<date>/site/`, with `latest` pointing at the newest run. The
mirror (~1 GB) and the CHB reference data live in docker volumes and are reused each night, so
only changed files are downloaded.

`deploy/nginx-netex.waarisdetrein.nl.conf` serves `latest/site` as https://netex.waarisdetrein.nl
and keeps earlier runs under `/archive/`. It needs root once:

```bash
sudo cp deploy/nginx-netex.waarisdetrein.nl.conf /etc/nginx/sites-available/netex.waarisdetrein.nl
sudo ln -sf /etc/nginx/sites-available/netex.waarisdetrein.nl /etc/nginx/sites-enabled/
sudo certbot --nginx -d netex.waarisdetrein.nl
sudo nginx -t && sudo systemctl reload nginx
```

## Resources

Memory decides how fast it runs: a 300 MB export needs about 2.5 GB per worker, and the validator
sizes its pool from the container's own limit (it reads the cgroup, not the host's free memory).
The unit asks for 32 GB, which lets all 8 cores work; 8 GB still finishes, with three workers.
A full run takes roughly an hour, most of it in the profile rules.

Schema validation is quick on conforming documents and slow on broken ones, because libxml2
backtracks through its content models for every error: with the key/keyref constraints on, the
613 MB national export takes about eight minutes on its own. `NETEX_MAX_MB` bounds *the schema*
by document size if a corpus ever lands in a bad state -- a document over it is still checked
against every rule, it just gets no schema verdict. Unset by default, and best left unset: a
nightly run has the night.

## Docker instead

`docker compose up -d` from the repository root runs the same image as a long-lived container
that sleeps until `RUN_AT`. Use this when there is no systemd to hand.
