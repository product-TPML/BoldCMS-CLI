def register(sub):
    p = sub.add_parser("login", help="log in and store the session")
    p.set_defaults(func=lambda cms, a: (cms.login(), {"logged-in": True, "base": cms.base})[1])
    p = sub.add_parser("whoami", help="show the logged-in user")
    p.set_defaults(func=lambda cms, a: cms.whoami())
    p = sub.add_parser("logout", help="forget the stored session")
    p.set_defaults(func=lambda cms, a: (cms.logout(), {"logged-out": True})[1])
