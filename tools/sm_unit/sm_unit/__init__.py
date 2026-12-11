"""sm-unit: the owner's command-line tool for stockManager units.

Talks to the REST API with a bearer token and encrypts unit secrets
locally with the ``age`` binary. The server only ever sees ciphertext.
"""

__version__ = "0.1.0"
