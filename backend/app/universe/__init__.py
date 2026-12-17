"""Daily universe discovery and the dynamic watchlist (M8, SPEC §B.7).

``filters``, ``discovery`` and ``watchlist`` are pure: no database, Redis or network. The runner fetches the
exchange responses, passes them in, and applies the returned plan in one transaction.
"""
