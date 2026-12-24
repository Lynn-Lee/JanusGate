set -eu
for user in jgtqa-bash jgtqa-sh; do
    printf '%s:%s\n' "$user" "${SSH_QA_PASSWORD:?}" | chpasswd
    install -d -m 700 -o "$user" "/home/$user/.ssh"
    printf '%s\n' "${SSH_QA_AUTHORIZED_KEY:?}" >"/home/$user/.ssh/authorized_keys"
done
unset SSH_QA_PASSWORD SSH_QA_AUTHORIZED_KEY
chmod 0755 /run/sshd
ssh-keygen -A
exec /usr/sbin/sshd -D -e -o PermitRootLogin=no -o Banner=/etc/ssh/qa_banner -o SetEnv=LANG=C.UTF-8
