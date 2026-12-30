# NAKAMA CAR iOS

App de iPhone/iPad (iOS 16+) que muestra la web publicada dentro de la app (WKWebView), igual que la de Android.

- Solo se abre `https://nakama-car-web-production.up.railway.app` dentro de la app; los demás enlaces, teléfonos, correos y WhatsApp se abren en su aplicación.
- La web ya respeta el notch, la isla dinámica y la barra inferior (`viewport-fit=cover` + `env(safe-area-inset-*)`), por eso ocupa toda la pantalla.
- Cámara y fotos: los campos de subida de archivos usan la cámara y la fototeca (permisos en `Info.plist`).
- Los PDF (presupuestos, facturas) se abren en la hoja de compartir de iOS (guardar en Archivos, AirDrop, WhatsApp…).
- Sin conexión aparece un botón «Riprova».
- No hay claves ni secretos en la app.

## Subir a TestFlight

1. Abrir `ios/NakamaCar.xcodeproj` con Xcode.
2. Target **NakamaCar** → *Signing & Capabilities*: elegir el **Team** de la cuenta de Apple Developer (Bundle ID `com.nakamacar.estimate`; si ya está en uso, cambiarlo ahí).
3. Dispositivo: *Any iOS Device (arm64)* → menú *Product → Archive*.
4. En el Organizer: *Distribute App → App Store Connect → Upload*.
5. En App Store Connect (My Apps → crear la app con el mismo Bundle ID) esperar a que termine el procesamiento y activar el grupo de pruebas de TestFlight.

Cada subida nueva necesita un número de compilación mayor (*Build* en el target; versión visible en `MARKETING_VERSION`).

## Comprobar sin firmar

```sh
xcodebuild -project ios/NakamaCar.xcodeproj -scheme NakamaCar -destination 'generic/platform=iOS Simulator' CODE_SIGNING_ALLOWED=NO build
```
