from getcsv import *
from parser import *
from openvpnconect import *

# Essential variables
vpngate_url = "http://www.vpngate.net/api/iphone/"

# Fetch data
vpngate_csv = fetch_vpngate_csv(vpngate_url)
print(vpngate_csv)

# Parsing and displaying servers logic
if vpngate_csv:
    # Parse into server data
    serverlist = parse_vpn_servers(vpngate_csv)

    #test print
    if serverlist:
        # Add filtering options
        

        for server in serverlist:
            print(server)
        
        #openvpn conect test
        config_text = "remote-cert-tls server\ndata-ciphers AES-128-CBC\n" + decode_openvpn_config(server['OpenVPN_ConfigData_Base64'])
        print(config_text)
        connect_vpn_from_config_string(config_text)


    else:
        print("Serverlist is empty.")

else:
    print("Failed to fetch CSV data.")