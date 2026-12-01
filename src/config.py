
import yaml

undefined = 42

class Config:

  def __init__(self, map):
    self.map = map
    self.extendedMap = {}
    self.keys = {}
    self.flatten(self.map, 0)

  def get(self, key, attribute, default=None):
    if key in self.extendedMap:
      parent = self.extendedMap[key]
      #print(f'parent {parent}')
      node = parent[key]
      if attribute in node :
        return node[attribute]
      if attribute in parent :
        return parent[attribute]
      if default is None :
        raise KeyError(f'{attribute} not defined at or above {key} in configuration map')
      return default
    else:
      if default is None :
        raise KeyError(f'{key} is not in the configuration map')
      return default

  def getChildren(self, key):
    children = []
    if key in self.map :
      for k, v in self.map[key].items():  # top level
        if isinstance(v, dict):
          children.append(k)
    return children

  def flatten(self, node, depth):
    if isinstance(node, dict):
      for k, v in node.items():  # top level
        if isinstance(v, dict):
          if k in self.extendedMap:
            print(f'duplicate key "{k}"')
          self.extendedMap[k] = node
          for k2, v2 in v.items():
            if isinstance(v2, dict):
              if k2 in self.extendedMap:
                print(f'duplicate key "{k2}"')
              self.extendedMap[k2] = v

  def buildTree(self, key, parent):
    node = parent[key]
    if isinstance(node, list):
      for v in node:
        self.flatten(parent, v)

    elif isinstance(node, dict):
      for k, v in node.items():
        if k in self.keys:
          raise ValueError(f'duplicate key {k} not allowed')
        #self.keys[k] = { 'p' : parent, 'v' : v }
        self.flatten(node, v)

    else:
      self.keys[key] = { 'p' : parent, 'v' : node }


