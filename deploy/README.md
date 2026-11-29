# Deploying the nightly run

The image is built by GitHub Actions and published to `ghcr.io/joelhaasnoot/netex-nl-validator`
for linux/amd64 and linux/arm64. The server only pulls and runs it.

## Rootless podman + systemd timer (recommended on a server)

A systemd timer running the container's `once` mode beats a long-lived container here: nothing
idles between runs, the logs land in the journal, a reboot cannot lose the schedule, and
`Persistent=true` catches up on a missed night.

```bash
loginctl enable-linger "$USER"                     # user units run without an active login
mkdir -p ~/.config/systemd/user ~/netex-reports
install -m644 deploy/netex-nl-validator.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now netex-nl-validator.timer

systemctl --user start netex-nl-validator.service  # run once now
journalctl --user -u netex-nl-validator -f         # watch it
systemctl --user list-timers netex-nl-validator\*  # when it next fires
```

Reports appear in `~/netex-reports/<date>/site/`, with `latest` pointing at the newest run. The
mirror (~1 GB) and the CHB reference data live in podman volumes and are reused each night, so
only changed files are downloaded.

To serve the newest report, point the web server at `~/netex-reports/latest/site` — it is static
HTML with no server-side anything. For nginx:

```nginx
location /netex/ {
    alias /home/joelhaasnoot/netex-reports/latest/site/;
    autoindex off;
}
```

## Resources

Give it ~8 GB of memory: a 330 MB export needs about 2 GB per worker while it is in memory, and
the validator sizes its worker pool from what is free. A full run takes roughly an hour; the
official NeTEx schema is ~200× slower per element than the profile schema, which is why
`NETEX_MAX_MB` bounds that pass to documents up to 60 MB.

## Docker instead

`docker compose up -d` from the repository root runs the same image as a long-lived container
that sleeps until `RUN_AT`. Use this when there is no systemd to hand.
