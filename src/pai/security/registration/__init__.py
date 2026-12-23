"""Who may create an account, and how (PAI-SEC-016): open registration, admin approval and invite codes.

``rules`` holds the pure decisions (mode from the settings, invite code format, the account's starting status);
``service`` applies them to the database for the auth and admin routes; ``models`` are the API shapes.
"""
