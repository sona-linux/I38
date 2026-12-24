#!/usr/bin/env bash

# This file is part of I38.

# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.

# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.

# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.

# Configuration settings
defaultCity="Raleigh, NC"
defaultLat="35.78"
defaultLon="-78.64"
tempUnit="F"
updateInterval=30

configDir="${XDG_CONFIG_HOME:-$HOME/.config}/stormux/I38"
configFile="$configDir/weather.conf"
mkdir -p "$configDir"

# --summary prints one line, such as "60 degrees and slight rain in Raleigh, NC", and exits.
summaryMode=0
[[ "${1:-}" == "--summary" ]] && summaryMode=1

# Initialize variables
cityName="Detecting..."
latitude=0.0
longitude=0.0
currentTemp="--"
currentHumidity="--"
currentWindSpeed="--"
currentWindSpeedMph="--"
currentConditions="Unknown"
weatherLastUpdate=0
severeWeatherAlerted=0

declare -a forecastDates=("--" "--" "--")
declare -a forecastFormattedDates=("--" "--" "--")
declare -a forecastMinTemps=("--" "--" "--")
declare -a forecastMaxTemps=("--" "--" "--")
declare -a forecastConditions=("Unknown" "Unknown" "Unknown")

declare -A weatherCodes
weatherCodes[0]="Clear sky"
weatherCodes[1]="Mainly clear"
weatherCodes[2]="Partly cloudy"
weatherCodes[3]="Overcast"
weatherCodes[45]="Fog"
weatherCodes[48]="Rime fog"
weatherCodes[51]="Light drizzle"
weatherCodes[53]="Moderate drizzle"
weatherCodes[55]="Dense drizzle"
weatherCodes[56]="Light freezing drizzle"
weatherCodes[57]="Dense freezing drizzle"
weatherCodes[61]="Slight rain"
weatherCodes[63]="Moderate rain"
weatherCodes[65]="Heavy rain"
weatherCodes[66]="Light freezing rain"
weatherCodes[67]="Heavy freezing rain"
weatherCodes[71]="Slight snow fall"
weatherCodes[73]="Moderate snow fall"
weatherCodes[75]="Heavy snow fall"
weatherCodes[77]="Snow flurries"
weatherCodes[80]="Slight rain showers"
weatherCodes[81]="Moderate rain showers"
weatherCodes[82]="Heavy rain showers"
weatherCodes[85]="Slight snow showers"
weatherCodes[86]="Heavy snow showers"
weatherCodes[95]="Thunderstorm"
weatherCodes[96]="Thunderstorm with slight hail"
weatherCodes[99]="Thunderstorm with heavy hail"

declare -a severeWeatherCodes=(65 67 75 82 86 95 96 99)

# Button return codes
refreshBtn=0
quitBtn=1
settingsBtn=2

trap 'pkill -P $$' EXIT INT TERM

# Load configuration if available
if [ -f "$configFile" ]; then
    # shellcheck source=/dev/null
    source "$configFile"
    # Convert lastWeatherUpdate string to integer if it exists
    [[ -n "$lastWeatherUpdate" ]] && weatherLastUpdate=$lastWeatherUpdate || weatherLastUpdate=0
    
    if [[ -n "$city" ]]; then
        cityName="$city"
    fi
    
    # Try to reload saved weather data
    if [[ "$weatherLastUpdate" -gt 0 && "$currentTemp" == "--" ]]; then
        [[ -n "$savedCurrentTemp" ]] && currentTemp="$savedCurrentTemp"
        [[ -n "$savedCurrentHumidity" ]] && currentHumidity="$savedCurrentHumidity"
        [[ -n "$savedCurrentConditions" ]] && currentConditions="$savedCurrentConditions"
        [[ -n "$savedCurrentWindSpeed" ]] && currentWindSpeedMph="$savedCurrentWindSpeed"
        
        for i in {0..2}; do
            varDate="savedForecastDate_$i"
            varMin="savedForecastMin_$i"
            varMax="savedForecastMax_$i"
            varCond="savedForecastCond_$i"
            
            [[ -n "${!varDate}" ]] && forecastFormattedDates[i]="${!varDate}"
            [[ -n "${!varMin}" ]] && forecastMinTemps[i]="${!varMin}"
            [[ -n "${!varMax}" ]] && forecastMaxTemps[i]="${!varMax}"
            [[ -n "${!varCond}" ]] && forecastConditions[i]="${!varCond}"
        done
    fi
fi

# Helper functions
time_diff() {
    local timestamp="$1"
    local now
    local diff
    now=$(date +%s)
    diff=$((now - timestamp))
    
    if [ $diff -lt 60 ]; then
        echo "just now"
    elif [ $diff -lt 3600 ]; then
        local minutes=$((diff / 60))
        echo "$minutes minute$([ $minutes -ne 1 ] && echo "s") ago"
    elif [ $diff -lt 86400 ]; then
        local hours=$((diff / 3600))
        echo "$hours hour$([ $hours -ne 1 ] && echo "s") ago"
    else
        local days=$((diff / 86400))
        echo "$days day$([ $days -ne 1 ] && echo "s") ago"
    fi
}

# Converts a Celsius reading from the API to the configured unit.
convert_temperature() {
    local celsius="$1"
    [[ -z "$celsius" || "$celsius" == "--" ]] && echo "--" && return
    [[ ! "$celsius" =~ ^-?[0-9]+(\.[0-9]+)?$ ]] && echo "--" && return

    if [[ "$tempUnit" == "C" ]]; then
        echo "$celsius"
        return
    fi
    local fahrenheit
    fahrenheit=$(echo "scale=1; ($celsius * 9/5) + 32" | bc -l)
    echo "$fahrenheit"
}

# Rounds to a whole number; awk keeps the decimal point independent of the locale.
round_number() {
    awk -v value="$1" 'BEGIN { printf "%d\n", (value < 0) ? value - 0.5 : value + 0.5 }'
}

kmh_to_mph() {
    local kmh="$1"
    [[ -z "$kmh" || "$kmh" == "--" ]] && echo "--" && return
    [[ ! "$kmh" =~ ^-?[0-9]+(\.[0-9]+)?$ ]] && echo "--" && return
    
    local mph
    mph=$(echo "scale=1; $kmh * 0.621371" | bc -l)
    echo "$mph"
}

format_date() {
    local isoDate="$1"
    [[ -z "$isoDate" || "$isoDate" == "--" ]] && echo "--" && return
    date -d "$isoDate" "+%A, %B %d" 2>/dev/null || echo "$isoDate"
}

# Save configuration
save_config() {
    local tempFile="${configFile}.$$"
    {
        printf 'city=%q\n' "$cityName"
        printf 'latitude=%q\n' "$latitude"
        printf 'longitude=%q\n' "$longitude"
        printf 'tempUnit=%q\n' "$tempUnit"
        printf 'updateInterval=%q\n' "$updateInterval"
        printf 'lastWeatherUpdate=%q\n' "$weatherLastUpdate"
        printf 'savedCurrentTemp=%q\n' "$currentTemp"
        printf 'savedCurrentHumidity=%q\n' "$currentHumidity"
        printf 'savedCurrentConditions=%q\n' "$currentConditions"
        printf 'savedCurrentWindSpeed=%q\n' "$currentWindSpeedMph"
        local i
        for i in 0 1 2; do
            printf 'savedForecastDate_%s=%q\n' "$i" "${forecastFormattedDates[i]}"
            printf 'savedForecastMin_%s=%q\n' "$i" "${forecastMinTemps[i]}"
            printf 'savedForecastMax_%s=%q\n' "$i" "${forecastMaxTemps[i]}"
            printf 'savedForecastCond_%s=%q\n' "$i" "${forecastConditions[i]}"
        done
    } > "$tempFile" && mv -f "$tempFile" "$configFile"
}

# Play severe weather alert sound using Sox
play_severe_weather_alert() {
    if command -v play &>/dev/null; then
        # Generate alert sound pattern using sox
        play -nqV0 synth 2 sine 853 sine 960 remix - norm -15 &
    fi
    
    # Also display notification if available
    if command -v notify-send &>/dev/null; then
        notify-send "Severe Weather Alert" "Severe weather conditions detected for $cityName: $currentConditions" -u critical
    fi
}

# Function to check if a value is in array
in_array() {
    local value="$1"
    shift
    local array=("$@")
    
    for item in "${array[@]}"; do
        if [[ "$item" == "$value" ]]; then
            return 0  # True, found in array
        fi
    done
    return 1  # False, not found
}

# Function to detect location
get_location() {
    # Only try location detection if we don't already have a city name
    if [[ "$cityName" == "Detecting..." ]]; then
        echo "Attempting to detect location via ipinfo.io..."
        
        # Try to fetch location data
        local locationData
        locationData=$(curl -s --connect-timeout 5 "https://ipinfo.io/json" 2>/dev/null)
        
        if [[ -n "$locationData" ]] && echo "$locationData" | jq -e '.city and .loc' &> /dev/null; then
            echo "Location data received successfully"
            cityName=$(echo "$locationData" | jq -r '.city // "Unknown"')
            local region
            region=$(echo "$locationData" | jq -r '.region // ""')
            # Add region/state to city name if available
            [[ -n "$region" ]] && cityName="$cityName, $region"
            
            # Extract coordinates directly from the "loc" field
            local loc
            loc=$(echo "$locationData" | jq -r '.loc // "0,0"')
            latitude=$(echo "$loc" | cut -d',' -f1)
            longitude=$(echo "$loc" | cut -d',' -f2)
            save_config
        else
            cityName="$defaultCity"
            latitude="$defaultLat"
            longitude="$defaultLon"
            save_config
        fi
    fi
}

# Function to fetch weather data
fetch_weather_data() {
    local now
    local elapsedMinutes
    now=$(date +%s)
    elapsedMinutes=$(( (now - weatherLastUpdate) / 60 ))
    
    # Only fetch if needed
    if [[ $weatherLastUpdate -eq 0 || $elapsedMinutes -ge $updateInterval ]]; then
        local url="https://api.open-meteo.com/v1/forecast?latitude=$latitude&longitude=$longitude&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m&daily=weather_code,temperature_2m_max,temperature_2m_min&timezone=auto"
        local response
        response=$(curl -s --connect-timeout 10 "$url" 2>/dev/null)
        
        if [[ -n "$response" ]] && echo "$response" | jq -e '.current.temperature_2m' &> /dev/null; then
            # Update current weather data
            local tempCelsius
            tempCelsius=$(echo "$response" | jq -r '.current.temperature_2m // "--"' 2>/dev/null)
            [[ "$tempCelsius" != "--" && "$tempCelsius" != "null" ]] && currentTemp=$(convert_temperature "$tempCelsius") || currentTemp="--"
            
            currentHumidity=$(echo "$response" | jq -r '.current.relative_humidity_2m // "--"' 2>/dev/null)
            [[ "$currentHumidity" == "null" ]] && currentHumidity="--"
            
            currentWindSpeed=$(echo "$response" | jq -r '.current.wind_speed_10m // "--"' 2>/dev/null)
            if [[ "$currentWindSpeed" != "--" && "$currentWindSpeed" != "null" ]]; then
                currentWindSpeedMph=$(kmh_to_mph "$currentWindSpeed")
            else
                currentWindSpeed="--"
                currentWindSpeedMph="--"
            fi
            
            local weatherCode
            weatherCode=$(echo "$response" | jq -r '.current.weather_code // 0' 2>/dev/null)
            [[ "$weatherCode" == "null" ]] && weatherCode=0
            currentConditions="${weatherCodes[$weatherCode]:-Unknown}"
            
            # Check for severe weather and play alert if needed. The summary runs unattended
            # and does not remember earlier alerts, so only the window alerts.
            if [[ $summaryMode -eq 1 ]]; then
                :
            elif in_array "$weatherCode" "${severeWeatherCodes[@]}"; then
                if [ "$severeWeatherAlerted" -eq 0 ]; then
                    play_severe_weather_alert
                    severeWeatherAlerted=1
                fi
            else
                # Reset alert flag if weather is no longer severe
                severeWeatherAlerted=0
            fi
            
            # Process forecast data (limited to 3 days)
            if echo "$response" | jq -e '.daily' &> /dev/null; then
                for i in {0..2}; do
                    # Process forecast data
                    forecastDates[i]=$(echo "$response" | jq -r ".daily.time[$i] // \"--\"" 2>/dev/null)
                    [[ "${forecastDates[i]}" != "--" && "${forecastDates[i]}" != "null" ]] && \
                        forecastFormattedDates[i]=$(format_date "${forecastDates[i]}") || forecastFormattedDates[i]="--"

                    local minTempC
                    minTempC=$(echo "$response" | jq -r ".daily.temperature_2m_min[$i] // \"--\"" 2>/dev/null)
                    [[ "$minTempC" != "--" && "$minTempC" != "null" ]] && \
                        forecastMinTemps[i]=$(convert_temperature "$minTempC") || forecastMinTemps[i]="--"

                    local maxTempC
                    maxTempC=$(echo "$response" | jq -r ".daily.temperature_2m_max[$i] // \"--\"" 2>/dev/null)
                    [[ "$maxTempC" != "--" && "$maxTempC" != "null" ]] && \
                        forecastMaxTemps[i]=$(convert_temperature "$maxTempC") || forecastMaxTemps[i]="--"

                    local code
                    code=$(echo "$response" | jq -r ".daily.weather_code[$i] // 0" 2>/dev/null)
                    [[ "$code" == "null" ]] && code=0
                    forecastConditions[i]="${weatherCodes[$code]:-Unknown}"
                done
            fi
            
            # Update timestamp
            weatherLastUpdate=$(date +%s)
            save_config
        else
            echo "Failed to fetch weather data. Response code: $?"
            if [[ -n "$response" ]]; then
                echo "First 100 chars of response: ${response:0:100}"
            fi
        fi
    fi
}

# Function to change location (for settings)
change_location() {
    local newLocation="$1"
    
    if [[ -n "$newLocation" && "$newLocation" != "$cityName" ]]; then
        # Try to parse the location using curl to a geocoding service
        local result
        result=$(curl -s --connect-timeout 10 "https://nominatim.openstreetmap.org/search?q=$newLocation&format=json" 2>/dev/null)
        
        if [[ -n "$result" ]] && echo "$result" | jq -e '.[0]' &> /dev/null; then
            cityName="$newLocation"
            latitude=$(echo "$result" | jq -r '.[0].lat // "0.0"')
            longitude=$(echo "$result" | jq -r '.[0].lon // "0.0"')
            
            # Force weather update
            weatherLastUpdate=0
            save_config
            return 0
        else
            yad --title "Location Error" --text="Could not find location: $newLocation" --button=gtk-ok
            return 1
        fi
    fi
    return 1
}

# Display weather information in a text-info dialog
display_weather() {
    local lastUpdateText="Never updated"
    [[ "$weatherLastUpdate" -gt 0 ]] && lastUpdateText="Last updated: $(time_diff "$weatherLastUpdate")"
    
    # Create the weather information text with proper line breaks
    weatherInfoText="Weather for $cityName
$lastUpdateText

Current Conditions
Temperature: ${currentTemp}° ${tempUnit}
Conditions: $currentConditions
Humidity: ${currentHumidity}%
Wind Speed: ${currentWindSpeedMph} mph

3-Day Forecast
────────────────────────────────────
${forecastFormattedDates[0]}
Temp: ${forecastMinTemps[0]}° to ${forecastMaxTemps[0]}° ${tempUnit}
Conditions: ${forecastConditions[0]}
────────────────────────────────────
${forecastFormattedDates[1]}
Temp: ${forecastMinTemps[1]}° to ${forecastMaxTemps[1]}° ${tempUnit}
Conditions: ${forecastConditions[1]}
────────────────────────────────────
${forecastFormattedDates[2]}
Temp: ${forecastMinTemps[2]}° to ${forecastMaxTemps[2]}° ${tempUnit}
Conditions: ${forecastConditions[2]}

End of text. Press Control+Home to return to the beginning."

    # Display in text-info dialog for screen reader accessibility
    echo "$weatherInfoText" | yad --pname=I38Weather \
        --title="I38 Weather Monitor" \
        --text-info \
        --show-cursor \
        --width=500 \
        --height=600 \
        --center \
        --button="Settings:$settingsBtn" \
        --button="Refresh:$refreshBtn" \
        --button="Close:$quitBtn"
    
    return $?
}

# Function to display settings dialog
display_settings() {
    local ret
    local unitChoices="^F!C"
    [[ "$tempUnit" == "C" ]] && unitChoices="F!^C"
    ret=$(yad --pname=I38WeatherSettings \
        --title="I38 Weather Settings" \
        --form \
        --width=400 \
        --center \
        --field="Location:":TEXT "$cityName" \
        --field="Current Coordinates:":LBL "Lat: $latitude, Lon: $longitude" \
        --field="Temperature Unit:":CB "$unitChoices" \
        --field="Update Interval (minutes):":NUM "$updateInterval!5..120!5" \
        --button="Cancel:1" \
        --button="Save:0")
    
    local saveResult=$?
    
    if [[ $saveResult -eq 0 && -n "$ret" ]]; then
        local newLocation
        local newUnit
        local newInterval
        newLocation=$(echo "$ret" | cut -d"|" -f1)
        newUnit=$(echo "$ret" | cut -d"|" -f3)
        newInterval=$(echo "$ret" | cut -d"|" -f4)
        
        # Apply any changes
        [[ -n "$newLocation" && "$newLocation" != "$cityName" ]] && change_location "$newLocation"
        [[ -n "$newUnit" && "$newUnit" != "$tempUnit" ]] && tempUnit="$newUnit" && weatherLastUpdate=0 && save_config
        [[ -n "$newInterval" && "$newInterval" != "$updateInterval" ]] && updateInterval="$newInterval" && save_config
    fi
}

print_summary() {
    # Cached readings older than this are too old to show as current.
    local maxAgeSeconds=$(( updateInterval * 3 * 60 ))
    local now
    now=$(date +%s)
    if [[ "$currentTemp" == "--" || $weatherLastUpdate -eq 0 || $(( now - weatherLastUpdate )) -gt $maxAgeSeconds ]]; then
        echo "Could not get weather information."
        return
    fi
    local temperature
    temperature=$(round_number "$currentTemp")
    local degreeWord="degrees"
    [[ "$temperature" == "1" || "$temperature" == "-1" ]] && degreeWord="degree"
    if [[ "$currentConditions" == "Unknown" ]]; then
        echo "$temperature $degreeWord in $cityName"
    else
        echo "$temperature $degreeWord and ${currentConditions,,} in $cityName"
    fi
}

if [[ $summaryMode -eq 1 ]]; then
    { get_location; fetch_weather_data; } &> /dev/null
    print_summary
    exit 0
fi

# Main loop
while : ; do
    get_location
    fetch_weather_data
    
    # Display weather using the text-info widget
    display_weather
    ret=$?
    
    # Handle button actions
    case $ret in
        "$refreshBtn")
            # Force a weather update
            weatherLastUpdate=0
            continue
            ;;
        "$settingsBtn")
            # Display settings dialog
            display_settings
            continue
            ;;
        "$quitBtn"|252)
            # Quit button or window closed
            break
            ;;
    esac
done

exit 0
