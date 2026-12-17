"""Opportunity scanner (M8, SPEC §B.7): bullish TA setups become template A plans with an evidence grade.

``scanner`` and ``grade`` are pure: no database, Redis or network. The runner maps ``ta_signals`` rows and the
latest ``signal_stats`` row to their inputs and stores the results in ``opportunities``.
"""
