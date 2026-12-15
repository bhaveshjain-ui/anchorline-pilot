"""Learning: after each trade closes, compare it with SPY over the same period (win > +0.5%, loss < -0.5%),
move the source's trust by trust_step within [trust_min, trust_max], and write a LearningLog note.
Future scores use the updated Source.trust_score automatically.
"""
