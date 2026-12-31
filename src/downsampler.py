
import time, math, logging, copy


class TopicContext:
  timestamp = 0
  payload = 0.0    # last payload
  mean = 0.0
  lastMean = 0.0
  reportedMean = 0.0
  numSamples = 0
  begin = True
  def __repr__(self):
    return f"{self.timestamp} payload:{toFix(self.payload,2)} mean:{toFix(self.mean,2)} reportedMean:{toFix(self.reportedMean,2)} numSamples:{self.numSamples} begin:{self.begin}"


toFix = lambda x, p : round(x, p)

class Downsampler:

  def __init__(self):
    self.storeMap = {}
    self.logger = logging.getLogger('downsampler')


  def digest(self, msg):
    # special case, no processing
    if getattr(msg,'passThrough', False):
      return msg  
    
    # it's not a JSON payload
    if type(msg.payload) is not dict:
      return self.digestScalar(msg) 
    
    # unpack messages with JSON payloads into a stream of 
    # individual messages with simple payloads
    m3 = copy.copy(msg)
    m3.payload = {}
    for k,v in msg.payload.items(): 
      m1 = copy.copy(msg)
      m1.topic = f"{msg.topic}/{k}"
      m1.payload = v
      m2 = self.digestScalar(m1)
      if m2 :
        m3.payload[k] = m2.payload

    return m3 if len(m3.payload) else None

  def digestScalar(self, msg):  

    topic = msg.topic

    # conditions to reset the store
    store = self.storeMap[topic] if topic in self.storeMap else TopicContext()
    if getattr(msg, 'reset', False):
      store = TopicContext()

    dateNow = math.floor(time.time())   # no rounding

    # check if maxPeriod has been reached

    timeDiff = 0; timeDiffLog = '' ; minTimeReached = True ; timeTrigger = False ;
    minSet = hasattr(msg, 'minPeriodSecs')
    maxSet = hasattr(msg, 'maxPeriodSecs')
    if minSet or maxSet :
      if not hasattr(msg, 'timestamp'):
        msg.timestamp = dateNow
      timeDiff = msg.timestamp - store.timestamp ;
      timeDiffLog = f'Δt:{round(timeDiff) }'
      if minSet :
        minTimeReached = timeDiff > (msg.minPeriodSecs)
      if maxSet :
        timeTrigger = timeDiff > (msg.maxPeriodSecs)

    # check if window size has been reached

    windowSizeTrigger = store.numSamples + 1 >= getattr(msg, 'windowSize', 10000)

    valueTrigger = True
    storeMeanView = False

    if isinstance(msg.payload, (int, float)):

    # check to see how much numeric payload has changed,  *** lastMean isn't set but not using percentages

    #percentageDiff = (msg.payload - store.reportedMean) * 100 * 2 / (msg.payload + store.lastMean) if store.numSamples else 0.0;

      valueDiff1 = abs(msg.payload - store.reportedMean) if store.numSamples else 0.0;
      valueDiff2 = abs(msg.payload - store.payload)
      valueTrigger = max(valueDiff1, valueDiff2) > getattr(msg, 'reportOnDiff', 0) ;

      store.mean = (store.mean * store.numSamples + msg.payload) / (store.numSamples + 1)
      storeMeanView = toFix(store.mean, getattr(msg, 'precision', 2))

      statusText = f'{msg.topic} {toFix(msg.payload,2)} mean:{toFix(storeMeanView,2)} num:{store.numSamples} {timeDiffLog}'
      self.logger.debug(statusText)
    else:
      valueTrigger = msg.payload != store.payload
      storeMeanView = msg.payload

    store.payload = msg.payload
    store.numSamples += 1;
    msg.numSamples = store.numSamples

    endTransition = minTimeReached and (valueTrigger or timeTrigger or windowSizeTrigger)  # write every maxGap
    triggers = 'triggers: ' + ("vt " if valueTrigger else "")  +  ("tt " if timeTrigger else "") + ("ws " if windowSizeTrigger else "");
    self.logger.debug(triggers) # to do put triggers into object ?

    #node.log(`${msg.topic} ${msg.lastPayload} mean: ${store.mean.toFixed(2)}, `
    #        + `diff% ${percentageDiff}% diff:${valueDiff} numSamples:${msg.numSamples} `
    #        + `bt ${beginTransition} et ${ endTransition }`);

    printIt = lambda name, x : print(f'{name}: {x}')

    #printIt('store.begin', store.begin)
    #printIt('endTransition', endTransition)

    if (store.begin or endTransition):
      msg.payload = storeMeanView ;
      store.reportedMean = store.mean ;  # don't need to reset store.mean because numSamples is zero
      store.numSamples = 0 ;
      store.timestamp = dateNow ;
      store.begin = False ;

    # const colour = endTransition ? 'red' : 'blue'
    # nodeStatus = { fill: colour, shape: "dot", text: statusText};

    self.storeMap[topic] = store
    self.logger.debug(store)
    return msg if endTransition else None;


from yahub_types import Msg

#   Test program

if __name__ == "__main__":

  d = Downsampler()
  
  def testRange(topic, inrange, cov):
    calcMean = 0.0
    digestMean = 0.0
    xlast =  0 
    xindex = 0
    for value in inrange:
      msg = Msg(topic, value)
      msg.windowSize = 12
      if isinstance(value, (int, float)):
        calcMean += value
      msg.reportOnDiff = cov
      res =  d.digest(msg)
      if res and isinstance(value, (int, float)):
        digestMean += res.payload * (xindex - xlast)
        xlast = xindex
      print(f"{value}   {str(res) if res else ''}") 
      xindex += 1 
    print(f"calcMean: {calcMean}, digestMean: {digestMean}")

  inrange = [10 * math.sin(10 * degree * 0.0174533) for degree in range(0,52)]
  testRange('abc', inrange, 2.5)

  testRange('ghi', [0, 0.0, 10, 0, 0, 0.0, 0], 2.5)

  testRange('ghi', ['htth', 'htth', 'tete', 'tete', 'tete', 'tets'], 2.5)

  mean = 0.0
  for degree in range(0,18):
    value = 10 * math.sin(10 * degree * 0.0174533)
    msg = Msg('def', { 'a' : value,  'b' : value * 2  })
    mean += value
    msg.reportOnDiff = 2.5
    #msg.passThrough = True
    res =  d.digest(msg)
    print(f"{value}   {str(res) if res else ''}")  

  print("")

