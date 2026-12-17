# Cree (ou remplace) le raccourci "Padel Radar" dans le dossier Demarrage de Windows :
# le worker se lance tout seul a l'ouverture de session (fenetre reduite).
# Pour l'enlever : supprimer "Padel Radar.lnk" dans shell:startup (Win+R puis shell:startup).
$startup = [Environment]::GetFolderPath('Startup')
$cible = 'C:\Users\allib\Desktop\Lancer Padel Radar.bat'
$lnk = Join-Path $startup 'Padel Radar.lnk'
$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = $cible
$s.WorkingDirectory = 'C:\Users\allib\Desktop\Padel radar\padel-analyse\padel-analyse\worker'
$s.WindowStyle = 7
$s.Description = 'Padel Radar - worker (analyse + envoi depuis le telephone)'
$s.Save()
Write-Output "Raccourci cree : $lnk"
Get-Item $lnk | Select-Object FullName, Length, LastWriteTime | Format-List
