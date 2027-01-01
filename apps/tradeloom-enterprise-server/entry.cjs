'use strict'
// A desktop can outlive the launcher reading its diagnostic pipes.
if (process.type === 'browser') {
  for (const output of [process.stdout, process.stderr]) {
    output?.prependListener('error', error => {
      if (error?.code !== 'EPIPE' && output.listenerCount('error') === 1) throw error
    })
  }
}

require('./main.cjs').start().catch(() => require('electron').app.exit(1))
