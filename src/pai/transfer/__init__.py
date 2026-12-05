"""Send a file from one of the user's devices to another, through the server.

    transfer.send (asks the user)  ->  source device uploads in resumable chunks  ->  server checks size + sha256
        ->  destination device downloads (resumable), checks again, saves without overwriting  ->  push "delivered"

The server only relays: the blob lives in a private temp file for the minutes the transfer takes and is deleted
when it is delivered, fails, is cancelled or expires. Both devices apply their OWN folder rules; neither trusts
the other or the server for what may be read or written. See README.md.
"""
