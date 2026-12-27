# Synology DSM certificate renewal (acme.sh + Cloudflare DNS-01), run weekly as root by the DSM Task Scheduler
# task "Renew synology.matthew-stratton.me certificate". Source of truth is THIS file; push it with
# `just synology-dsm-cert-script-deploy` (installs to /var/services/homes/certadmin/cert-renew.sh on the NAS).
# Credentials are NOT in git: they live only on the NAS in cert-renew.env (mode 600), which defines
# SYNO_Username, SYNO_Password, SYNO_Certificate, SYNO_Create, SYNO_Scheme, SYNO_Host, SYNO_Port, CF_Token, CF_Zone_ID.
# See docs/04-networking.md ("Synology DSM TLS").
#
# Renew when due, then deploy whenever the cert DSM holds differs from the one acme.sh holds. (The old
# `renew && deploy` chain skipped the deploy whenever renew exited non-zero, e.g. 2 = "not yet due", and logged
# nothing; DSM served an expired cert for ~11 months.) POSIX sh: the Task Scheduler runs this without a shebang.
. /var/services/homes/certadmin/cert-renew.env
export SYNO_Username SYNO_Password SYNO_Certificate SYNO_Create SYNO_Scheme SYNO_Host SYNO_Port CF_Token CF_Zone_ID

LOG=/var/services/homes/certadmin/cert-renew.log
ACME=/usr/local/share/acme.sh
ACMECER="$ACME/$SYNO_Certificate/$SYNO_Certificate.cer"
DSMCER=/usr/syno/etc/certificate/_archive/Rf2imn/cert.pem   # DSM certificate id (see _archive/INFO)
fp() { openssl x509 -in "$1" -noout -fingerprint -sha256 2>/dev/null; }
{
  echo "=== $(date) start ==="
  "$ACME/acme.sh" --renew -d "$SYNO_Certificate" --home "$ACME"
  echo "renew exit code: $? (2 = not yet due)"
  if [ "$(fp "$ACMECER")" != "$(fp "$DSMCER")" ]; then
    echo "DSM certificate differs from acme.sh certificate, deploying"
    "$ACME/acme.sh" --deploy -d "$SYNO_Certificate" --insecure --deploy-hook synology_dsm \
      --reloadcmd "/usr/local/bin/reload-certs.sh" --dnssleep 20 --home "$ACME"
    rc=$?
    echo "deploy exit code: $rc"
  else
    echo "DSM certificate already current, nothing to deploy"
    rc=0
  fi
  echo "=== $(date) end ==="
} >> "$LOG" 2>&1
tail -n 200 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
exit ${rc:-0}
