import asyncio
import logging
from datetime import datetime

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
        allprops = list(msg.payload.keys())
        for prop in allprops:
          if prop not in msg.payload:
            continue
          # note that topic is discarded in favour of the property name
          await self.populate(msg.timestamp, msg.measurement , prop, msg.payload[prop])
      else:
        await self.populate(msg.timestamp, msg.measurement, msg.topic, msg.payload)

      if "update_event" in self.shared_state:
        self.shared_state["update_event"].set()


  def _addColumn(self, name):
    self.cols[name] = {   'name' : name,
                          'label': name,
                          'field': name,
                          'sortable':True,'align':'left' }    


  async def populate(self, timestamp, index, column, val):
    self.logger.debug(f'index:{index} {column}:{val}')

    self._addColumn('timestamp')
    self._addColumn('index')
    [self._addColumn(prop) for prop in self.properties]
    self._addColumn(column)

    row = self.rows[index] if index in self.rows else {}
    human_timestamp = timestamp if isinstance(timestamp, datetime) else datetime.fromtimestamp(timestamp)
    self.rows[index] =  row | { 'timestamp': human_timestamp.strftime('%Y-%m-%d %H:%M:%S'), 'index': index, column: val }

  # do we need to be careful about reloading cols and rows when no change in values?

  def updateTable(self, table):    
    table.rows = list(self.rows.values())
    table.columns = list(self.cols.values())
    table.update()


def init_dashboard(app, dashboard):

  @ui.page('/')
  def home():
    #ui.page_title('Yahub dashboard')
    ui.label(f'{dashboard.yahub.hostname} Yahub').classes('text-2xl font-bold mb-4')
    data_table = ui.table(
      title = 'Live values',
      rows=[],
      row_key='device'
    ).classes('w-full max-w-3xl')

    update_event = dashboard.shared_state.setdefault("update_event", asyncio.Event())

    # Background task tied to the client session listening for the event
    async def watch_for_updates():

      while True:
        dashboard.updateTable(data_table)
        await asyncio.sleep(1)
        await update_event.wait()
        update_event.clear()

    # Start the listener task when the page loads
    ui.timer(1, lambda: asyncio.create_task(watch_for_updates()), once=True)

  @ui.page('/queues')
  def queues():
    #ui.page_title('Yahub Queues')
    ui.label('abcd efgh')

  ui.run_with(app, title=f'{dashboard.yahub.hostname} Yahub')
