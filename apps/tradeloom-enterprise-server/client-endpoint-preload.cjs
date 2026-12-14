'use strict'

const { contextBridge, ipcRenderer } = require('electron')
contextBridge.exposeInMainWorld('clientEndpoint', Object.freeze({
  read: () => ipcRenderer.invoke('tl-server:client-endpoint', 'read'),
  saveCompany: name => ipcRenderer.invoke('tl-server:client-endpoint', 'company-save', name),
  copy: () => ipcRenderer.invoke('tl-server:client-endpoint', 'copy'),
  save: url => ipcRenderer.invoke('tl-server:client-endpoint', 'save', url),
  probe: url => ipcRenderer.invoke('tl-server:client-endpoint', 'probe', url),
  zones: token => ipcRenderer.invoke('tl-server:client-endpoint', 'zones', token),
  onPublishProgress: callback => {
    if (typeof callback === 'function') ipcRenderer.on('tl-server:publish-progress', (_event, message) => callback(message))
  },
  publish: settings => ipcRenderer.invoke('tl-server:client-endpoint', 'publish', settings),
  activate: url => ipcRenderer.invoke('tl-server:client-endpoint', 'activate', url),
}))
