#!/bin/sh
# Install the nightly run on a host that already has Docker. Run as the user that will own it.
# Everything here is unprivileged; the nginx vhost and its certificate need root and are listed
# at the end rather than done for you.
set -eu

REPORTS="${REPORTS:-/var/www/netex.waarisdetrein.nl}"
IMAGE="${IMAGE:-ghcr.io/joelhaasnoot/netex-nl-validator:latest}"
# The image runs as this unprivileged uid, so the reports directory must belong to it. nginx only
# reads, which 755 allows.
CONTAINER_UID=10001
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

echo "==> checking prerequisites"
command -v docker >/dev/null || { echo "docker not found"; exit 1; }
docker info >/dev/null 2>&1 || { echo "cannot talk to the docker daemon as $(id -un)"; exit 1; }
owner=$(stat -c %u "$REPORTS" 2>/dev/null || echo missing)
if [ "$owner" != "$CONTAINER_UID" ]; then
    echo "$REPORTS must be owned by uid $CONTAINER_UID (the user inside the image):"
    echo "    sudo mkdir -p $REPORTS && sudo chown $CONTAINER_UID:$CONTAINER_UID $REPORTS"
    exit 1
fi

echo "==> pulling $IMAGE"
docker pull --quiet "$IMAGE"

echo "==> installing user units"
loginctl enable-linger "$(id -un)" 2>/dev/null || true   # so the timer runs without a login
mkdir -p "$HOME/.config/systemd/user"
sed "s|^Environment=IMAGE=.*|Environment=IMAGE=$IMAGE|; s|^Environment=REPORTS=.*|Environment=REPORTS=$REPORTS|" \
    "$here/netex-nl-validator.service" > "$HOME/.config/systemd/user/netex-nl-validator.service"
cp "$here/netex-nl-validator.timer" "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now netex-nl-validator.timer

echo "==> done"
systemctl --user list-timers 'netex-nl-validator*' --no-pager || true
cat <<NOTE

First run now:      systemctl --user start netex-nl-validator.service
Watch it:           journalctl --user -u netex-nl-validator -f
Reports:            $REPORTS/latest/site/index.html

Still needs root, once:
    sudo cp $here/nginx-netex.waarisdetrein.nl.conf /etc/nginx/sites-available/netex.waarisdetrein.nl
    sudo ln -sf /etc/nginx/sites-available/netex.waarisdetrein.nl /etc/nginx/sites-enabled/
    sudo certbot --nginx -d netex.waarisdetrein.nl
    sudo nginx -t && sudo systemctl reload nginx
NOTE
