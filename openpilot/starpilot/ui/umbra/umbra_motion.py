"""The Umbra wake timeline, in elapsed monotonic seconds."""
END=1.45

def fade(t,start,end):
  v=min(1.,max(0.,(t-start)/(end-start)))
  return round(255*v*v*(3-2*v))

def layers(t):
  return fade(t,0,.4),fade(t,.4,.85),fade(t,.85,END)
