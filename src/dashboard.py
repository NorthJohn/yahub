import os
import asyncio
import logging
from yahub import Msg, Yahub, TerminateTaskGroup
from downsampler import Downsampler

from nicegui import ui

class Dashboard :

  cols = {}
  rows = {}
  events = {}
  shared_state = {}

  def __init__(self, yahub, config, root):
    self.yahub = yahub
    self.config = config
    self.root = root
    self.properties = self.config.get(self.root, 'properties', [])

    self.queue = asyncio.Queue(self.config.get(self.root, 'queueSize',100))
    self.logger = logging.getLogger(root)

  def enqueue(self, msg):
    try :
      self.queue.put_nowait(msg)
    except asyncio.QueueFull as ex :
      self.logger.warning(f"queue full {str(ex)}")   # but just discard and carry on


  async def run(self):
    self.logger.debug('coroutine started')
    while True:
      msg = await self.queue.get()
      if type(msg.payload) is dict:
        for prop in self.properties:
          if prop not in msg.payload:
            continue
          await self.populate(msg.timestamp, prop, msg.topic, msg.payload[prop])
      else:
        await self.populate(msg.timestamp, msg.measurement, msg.topic, msg.payload)

  def addColumn(self, name):
    self.cols[name] = {   'name' : name,
                          'label': name,
                          'field': name,
                          'sortable':True,'align':'left' }    


  async def populate(self, timestamp, measurement, device, val):
    self.logger.debug(f'measurement:{measurement} device:{device} val:{val}')
    [self.addColumn(prop) for prop in self.properties]
    self.addColumn(measurement)

    row = self.rows[device] if device in self.rows else {}
    self.rows[device] =  row | { 'device' : device, 'timestamp' : timestamp, measurement : val }

    if "update_event" in self.shared_state:
      self.shared_state["update_event"].set()

  # do we need to be careful about reloading cols and rows when no change in values?

  def updateTable(self, table):    
    table.rows = list(self.rows.values())
    table.columns = list(self.cols.values())
    table.update()


def init_dashboard(app, dashboard):

  @ui.page('/')
  def main_page():
    ui.label(f'Yahub dashboard').classes('text-2xl font-bold mb-4')
    data_table = ui.table(
      title = 'Live values',
      rows=[],
      row_key='device'
    ).classes('w-full max-w-3xl')

    update_event = dashboard.shared_state.setdefault("update_event", asyncio.Event())

    # Background task tied to the client session listening for the event
    async def watch_for_updates():

      while True:
        await update_event.wait()
        update_event.clear()
        dashboard.updateTable(data_table)
        await asyncio.sleep(1)

    # Start the listener task when the page loads
    ui.timer(0.1, lambda: asyncio.create_task(watch_for_updates()), once=True)

  logging.getLogger('nicegui').setLevel(logging.WARNING)
  ui.run_with(app, title="Yahub Dashboard")