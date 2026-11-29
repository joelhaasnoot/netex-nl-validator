# Deploying the nightly run

The image is built by GitHub Actions and published to `ghcr.io/joelhaasnoot/netex-nl-validator`
for linux/amd64 and linux/arm64. The server only pulls and runs it.

## Docker + systemd timer (how the live copy runs)

A systemd timer running the container's `once` mode beats a long-lived container here: nothing
idles between runs, the logs land in the journal, a reboot cannot lose the schedule, and
`Persistent=true` catches up on a missed night. Podman works the same way (the image is OCI); it
is simply not installed on that host, and a second container runtime there would earn nothing.

```bash
# uid 10001 is the unprivileged user inside the image; nginx only needs to read (755).
sudo mkdir -p /var/www/netex.waarisdetrein.nl && sudo chown 10001:10001 /var/www/netex.waarisdetrein.nl
./deploy/install-on-server.sh          # pulls the image, installs the user timer, enables linger

systemctl --user start netex-nl-validator.service  # run once now
journalctl --user -u netex-nl-validator -f         # watch it
systemctl --user list-timers netex-nl-validator\*  # when it next fires
```

Reports appear in `/var/www/netex.waarisdetrein.nl/<date>/site/`, with `latest` pointing at the newest run. The
mirror (~1 GB) and the CHB reference data live in podman volumes and are reused each night, so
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

Give it ~8 GB of memory: a 330 MB export needs about 2 GB per worker while it is in memory, and
the validator sizes its worker pool from what is free. A full run takes roughly an hour; the
official NeTEx schema is ~200× slower per element than the profile schema, which is why
`NETEX_MAX_MB` bounds that pass to documents up to 60 MB.

## Docker instead

`docker compose up -d` from the repository root runs the same image as a long-lived container
that sleeps until `RUN_AT`. Use this when there is no systemd to hand.
