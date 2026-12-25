import type { CapacitorConfig } from '@capacitor/cli';

const config: CapacitorConfig = {
  appId: 'org.nosignalmaps.app',
  appName: 'NoSignalMaps',
  webDir: 'dist',
  server: {
    androidScheme: 'https',
    iosScheme: 'capacitor'
  },
  ios: {
    contentInset: 'automatic',
    limitsNavigationsToAppBoundDomains: false
  },
  android: {
    allowMixedContent: false,
    captureInput: true
  },
  plugins: {
    Filesystem: {
      // Uses Directory.Documents for user-accessible .mbtiles/.kml Share Sheet & Directory.Data for .zim storage
    }
  }
};

export default config;
