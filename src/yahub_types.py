
from __future__ import annotations

import math, time
from datetime import datetime
from typing import Any

# the concept of topic and payload concept comes from node-red 

class Msg:
  timestamp: int
  measurement: str
  fields: dict
  tags: dict
  maxPeriodSecs: int
  minPeriodSecs: int
  passThrough: bool
  reportOnDiff: float

  def __init__(self, topic: str, payload, ifname=None):
    self.topic = topic
    self.payload = payload
    self.ifname = ifname

  def unpackPayload(self) -> list[Msg]:
    # into a stream of separate messages
    if type(self.payload) is not dict:
      return([self])
    msgs = []
    for k, v in self.payload.items() :
      m = Msg(self.topic, v, self.ifname)
      m.measurement = k
      if hasattr(self, 'label'):
        m.label = self.label # pyright: ignore[reportAttributeAccessIssue]
      msgs.append(m)
    return msgs


  '''
    apply default configuration to the fields used
    by influx if they haven't already been set
  '''
  def prepareDataForInflux(self, hostname):
    if not hasattr(self, 'measurement'):
      self.measurement = 'sensor'

    if not hasattr(self, 'fields'):
      self.fields = self.payload if type(self.payload) is dict else { self.topic : self.payload }

    if not hasattr(self, 'tags'):
      self.tags = {}

    if not hasattr(self, 'timestamp'):
      self.timestamp = getattr(self, 'timestamp', (math.floor(time.time()/10)) * 10 ) # round to nearest 10 secs

    if not hasattr(self, 'time'):
      self.time = datetime.fromtimestamp(self.timestamp)

    self.topic = self.topic.replace(" ","_") if self.topic else 'notopic'
    return self    

  def __repr__(self):
    return f'{self.topic} : {str(self.payload)}'


class TerminateTaskGroup(Exception):
    """Exception raised to terminate a task group."""
