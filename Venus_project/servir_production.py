"""Serve Venus in production mode for the remote access (ouvrir_acces.ps1).

waitress listens on 127.0.0.1 only, so the application is reachable from the
outside through the Cloudflare tunnel alone.  cloudflared, on the same
machine, is the only trusted proxy: its X-Forwarded-Proto header makes Django
see the requests as https (secure cookies, CSRF origin check) and its
X-Forwarded-For header gives the visitor's address.
"""
import argparse
import os


def main(argv=None):
    parser = argparse.ArgumentParser(description='Serveur de production de Venus (waitress).')
    parser.add_argument('--port', type=int, default=8010)
    parser.add_argument('--threads', type=int, default=6)
    options = parser.parse_args(argv)

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'Venus_project.settings')
    import waitress

    from Venus_project.wsgi import application

    waitress.serve(
        application,
        host='127.0.0.1',
        port=options.port,
        threads=options.threads,
        trusted_proxy='127.0.0.1',
        trusted_proxy_count=1,
        trusted_proxy_headers={'x-forwarded-proto', 'x-forwarded-for'},
        clear_untrusted_proxy_headers=True,
        ident='Venus',
        # Live answers: send each piece at once instead of grouping 18 kB.
        send_bytes=1,
    )


if __name__ == '__main__':
    main()
