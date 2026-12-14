const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('tradeloomEnterprise', {
  checkCompany: address => ipcRenderer.invoke('enterprise:check-company', address),
  confirmCompany: address => ipcRenderer.invoke('enterprise:confirm-company', address),
  openBrowserLogin: () => ipcRenderer.invoke('enterprise:open-browser-login'),
  getConfig: () => ipcRenderer.invoke('enterprise:get-config'),
  signIn: (credentials) => ipcRenderer.invoke('enterprise:sign-in', credentials),
  signOut: reason => ipcRenderer.invoke('enterprise:sign-out', reason),
  verifyCode: (code) => ipcRenderer.invoke('enterprise:verify-code', code),
  resendCode: () => ipcRenderer.invoke('enterprise:resend-code'),
  describeDeepSeekKey: () => ipcRenderer.invoke('enterprise:describe-deepseek-key'),
  saveDeepSeekKey: (token, value) => ipcRenderer.invoke('enterprise:write-deepseek-key', token, 'set', value),
  removeDeepSeekKey: token => ipcRenderer.invoke('enterprise:write-deepseek-key', token, 'unset'),
  restartLogin: () => ipcRenderer.invoke('enterprise:restart-login'),
})
