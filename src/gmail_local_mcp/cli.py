"""CLI for authorization, sync, watch, search, and diagnostics."""
import argparse
import json
import sys
import time
from . import db
from .config import home, lock_path, token_path
from .sync import sync


def run_once(full=False, delay=0.0, allow_large_deletions=False):
    from filelock import FileLock, Timeout
    from .auth import service
    home().mkdir(parents=True,exist_ok=True)
    try:
        with FileLock(str(lock_path()),timeout=0):
            api=service()
            con=db.connect()
            try:
                return sync(con,api,force_full=full,delay=delay,allow_large_deletions=allow_large_deletions)
            finally:
                con.close()
    except Timeout as e:
        raise RuntimeError("Another Gmail index worker is already running (tray/watch/sync). Stop it first.") from e


def main(argv=None):
    parser=argparse.ArgumentParser(prog="gmail-local",description="Read-only Gmail SQLite indexer")
    cmd=parser.add_subparsers(dest="command",required=True)
    authp=cmd.add_parser("auth", help="Authorize Google OAuth desktop client (interactive)")
    authp.add_argument("--client",required=True,help="Downloaded Google OAuth Desktop client JSON")
    syncp=cmd.add_parser("sync",help="Sync changes; first run automatically performs full scan")
    syncp.add_argument("--delay",type=float,default=0.0,help="Seconds between new-message API calls")
    fullp=cmd.add_parser("full",help="Full reconciliation, resumable; expensive for large mailboxes")
    fullp.add_argument("--delay",type=float,default=0.0)
    fullp.add_argument("--allow-large-deletions",action="store_true",help="Accept >30% mailbox reduction after fully validated scan")
    watchp=cmd.add_parser("watch",help="Background continuous sync with retries")
    watchp.add_argument("--interval",type=int,default=900,help="Seconds between attempts (default 900)")
    status=cmd.add_parser("status",help="Show local index status")
    doctor=cmd.add_parser("doctor",help="Check credentials and connectivity")
    searchp=cmd.add_parser("search",help="Search SQLite from terminal")
    searchp.add_argument("query",nargs="?",default="")
    searchp.add_argument("--from",dest="sender",default="")
    searchp.add_argument("--after",default="")
    searchp.add_argument("--before",default="")
    searchp.add_argument("--limit",type=int,default=10)
    args=parser.parse_args(argv)
    try:
        if args.command=="auth":
            from .auth import authorize
            print("Authorized Gmail account:",authorize(args.client))
            print("OAuth token saved to",token_path())
        elif args.command in ("sync","full"):
            run_once(full=args.command=="full",delay=args.delay,
                     allow_large_deletions=getattr(args,"allow_large_deletions",False))
        elif args.command=="watch":
            print("Watching Gmail; press Ctrl+C to stop.",flush=True)
            try:
                while True:
                    try:
                        run_once()
                    except Exception as e:
                        print(f"Sync failed (retry later): {type(e).__name__}: {e}",file=sys.stderr,flush=True)
                    time.sleep(max(args.interval,30))
            except KeyboardInterrupt:
                print("Stopped.")
        elif args.command=="status":
            with db.connect() as con:
                print(json.dumps(db.stats(con),indent=2))
        elif args.command=="doctor":
            print("Data folder:",home())
            print("OAuth token:","found" if token_path().exists() else "missing (run auth)")
            from .auth import service
            api=service()
            profile=api.users().getProfile(userId="me").execute(num_retries=5)
            print("Connected to:",profile["emailAddress"])
            with db.connect() as con:
                print("Indexed messages:",db.stats(con)["total_messages"])
        elif args.command=="search":
            from .server import search_mail
            result=search_mail(args.query,from_addr=args.sender,after=args.after,before=args.before,limit=args.limit)
            print(json.dumps(result,indent=2,ensure_ascii=False))
    except Exception as e:
        print(f"ERROR: {type(e).__name__}: {e}",file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
