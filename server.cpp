#include <bits/stdc++.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <unistd.h>
#include <thread>
#include <mutex>
#include <cstdio>   // for rename()

using namespace std;

class Node{
    public:
        string key;
        string value;
        Node* frontptr;
        Node* backptr;
    public:
        Node(string data,string val){
            key=data;
            value=val;
            frontptr=NULL;
            backptr=NULL;
        }
};

int max_size;
unordered_map<string, Node*> mpp;
Node* head;     // dummy head and tail for easy accessing
Node* tail;

int N=0;

//declare removeNode before deleteNode
// remove node from its place
void removeNode(Node* node){
    node->frontptr->backptr=node->backptr;
    node->backptr->frontptr=node->frontptr;
}

// delete least used node
void deleteNode(Node* node){
    removeNode(node);
    mpp.erase(node->key);
    delete(node);
} 

//put the recently use node in the front
void placeFront(Node* node){
    head->frontptr->backptr=node;
    node->frontptr=head->frontptr;
    head->frontptr=node;
    node->backptr=head;
}

//initialising required for LRU
void LRUCache(int capacity) {
    head=new Node("","");
    tail=new Node("","");
    head->frontptr=tail;
    tail->backptr=head;
    max_size=capacity;
}


mutex mtx;
//mutex is just a lock when i call lock_guard mutex myLock(mtx);
//it gets locked and gets unlocked when it comes out of the bracket, thats why use bracket


void putInternal(string key, string value) { //inserts into map and DLL
    if (mpp.find(key) == mpp.end()) {

        if (mpp.size() == max_size) {
            deleteNode(tail->backptr);
        }

        Node* temp = new Node(key, value);

        mpp.insert({key, temp});
        placeFront(temp);
    }
    else {
        mpp[key]->value = value;

        removeNode(mpp[key]);
        placeFront(mpp[key]);
    }
}

void deleteInternal(string key) { //deletes from map and DLL
    if (mpp.find(key) != mpp.end()) {
        deleteNode(mpp[key]);
    }
}

vector<vector<string>> parse(string& buffer) { // parses the RESP formatted string into a vector of commands, where each command is a vector of strings
    vector<vector<string>> result;

    while (!buffer.empty()) {

        vector<string> command;
        size_t pos = 0;

        if (buffer[pos] != '*') {
            throw runtime_error("Invalid RESP");
        }

        pos++;

        size_t end = buffer.find("\r\n", pos);

        if (end == string::npos) {
            return result; // incomplete
        }

        int count = stoi(buffer.substr(pos, end - pos));
        pos = end + 2;

        for (int i = 0; i < count; i++) {

            if (pos >= buffer.size()) {
                return result; // incomplete
            }

            if (buffer[pos] != '$') {
                throw runtime_error("Expected bulk string");
            }

            pos++;

            end = buffer.find("\r\n", pos);

            if (end == string::npos) {
                return result; // incomplete
            }

            int len = stoi(buffer.substr(pos, end - pos));
            pos = end + 2;

            if (buffer.size() - pos < len + 2) {
                return result; // incomplete
            }

            string value = buffer.substr(pos, len);
            command.push_back(value);

            pos += len;

            if (buffer.substr(pos, 2) != "\r\n") {
                throw runtime_error("Missing CRLF");
            }

            pos += 2;
        }

        result.push_back(command);

        buffer.erase(0, pos);
    }

    return result;
}

string encodeRESP(vector<string> command) { // encodes the command into RESP format for saving into the log file
    string result;

    result += "*" + to_string(command.size()) + "\r\n";

    for (string &arg : command) {
        result += "$" + to_string(arg.length()) + "\r\n";
        result += arg + "\r\n";
    }

    return result;
}

void saveToFile(ofstream &outFile) { // saves the current state of the DLL {LRU to MRU} to a file in RESP format once every 50 operations
    if (!outFile.is_open()) {
        cout << "error opening file" << endl;
        return;
    }

    Node* node = tail->backptr;

    while (node != head) {
        outFile << "$" << node->key.length() << "\r\n";
        outFile << node->key << "\r\n";

        outFile << "$" << node->value.length() << "\r\n";
        outFile << node->value << "\r\n";

        node = node->backptr;
    }
}

bool readComponent(ifstream &inFile, string &result) { // reads a single component {key, value} from the file and returns true if successful, false otherwise

    string line;

    if (!getline(inFile, line)) {
        return false;
    }

    if (!line.empty() && line.back() == '\r') {
        line.pop_back(); // Remove the trailing '\r' character if present
    }

    if (line.empty() || line[0] != '$') {
        return false;
    }

    int len = stoi(line.substr(1)); //substr syntax is substr(start_index, length) and here we are taking the substring from index 1 to the end of the string to remove the '$' character and convert it to an integer using stoi.
    result.resize(len);

    inFile.read(&result[0], len); //write the next <len> characters directly into the string from the file

    if (inFile.gcount() != len) { 
        return false;
    }

    // consume \r\n
    char crlf[2];

    inFile.read(crlf, 2);

    if (crlf[0] != '\r' || crlf[1] != '\n') {
        return false;
    }

    return true;
}


void loadFromFile(ifstream &inFile) { //reconstructs the cache from the file by reading key-value pairs and inserting them into the cache using put Internal function

    string key, value;

    while (true) {

        if (!readComponent(inFile, key)) {
            break;
        }

        if (!readComponent(inFile, value)) {
            break;
        }

        putInternal(key, value);
    }
}

void replayLog(ifstream &logFile) { 
    string buffer(
        (istreambuf_iterator<char>(logFile)),
        istreambuf_iterator<char>()
    );

    vector<vector<string>> commands = parse(buffer);

    for (auto &command : commands) {
        if (command.empty())
            continue;

        if (command[0] == "SET" && command.size() == 3) {
            putInternal(command[1], command[2]);
        }
        else if (command[0] == "DELETE" && command.size() == 2) {
            deleteInternal(command[1]);
        }
        else if (command[0] == "GET" && command.size() == 2) {
            // replaying a GET only refreshes recency
            if (mpp.find(command[1]) != mpp.end()) {
                removeNode(mpp[command[1]]);
                placeFront(mpp[command[1]]);
            }
        }
    }
}

void appendLog(string op) { // to save into the log file in case of power cut, we append the operation to the log file
    ofstream logFile("log.aof", ios::app);

    if (!logFile.is_open()) {
        cout << "Error opening log file" << endl;
        return;
    }

    logFile << op;
    logFile.close();
}

// to save data incase of power cut, every 50 operations we take a snapshot of the current state of the cache and save it to a file, and clear the log file
void snapshotState() {
    ofstream tempFile("data.txt.tmp");

    if (!tempFile.is_open()) {
        cout << "Error opening temporary snapshot file" << endl;
        return;
    }

    saveToFile(tempFile);
    tempFile.close();

    if (rename("data.txt.tmp", "data.txt") != 0) {
        cout << "Snapshot rename failed" << endl;
        return;
    }

    ofstream clearLog("log.aof", ios::trunc);// Open the log file in truncate mode to clear its contents
    clearLog.close();// Clear the log file

    N = 0;
}

//so if i use any variable inside the function i defenitely have to declare them before the function


string get(string key) { 

    if (mpp.find(key) == mpp.end()) {
        return "not found";
    }

    removeNode(mpp[key]);
    placeFront(mpp[key]);

    appendLog(
        encodeRESP({"GET", key})
    );

    N++;

    if (N >= 50) {
        snapshotState();
    }

    return mpp[key]->value;
}
    
void put(string key, string value) {

    putInternal(key, value);

    appendLog(
        encodeRESP({"SET", key, value})
    );

    N++;

    if (N >= 50) {
        snapshotState();
    }
}

string DELETE(string key) {

    if (mpp.find(key) == mpp.end()) {
        return "not found";
    }

    deleteInternal(key);

    appendLog(
        encodeRESP({"DELETE", key})
    );

    N++;

    if (N >= 50) {
        snapshotState();
    }

    return "OK";
}



void handleClient(int clientSocket) {
    string buffer;
    char temp[1024];

    while (true) {
        int bytesRead = recv(clientSocket, temp, sizeof(temp), 0);

        if (bytesRead <= 0) {
            close(clientSocket);
            return;
        }

        buffer.append(temp, bytesRead);

        vector<vector<string>> commands;
    try {
        commands = parse(buffer);
    } catch (const exception& e) {
        string response = "Error: malformed RESP input\r\n";
        send(clientSocket, response.c_str(), response.length(), 0);
        close(clientSocket);
        return;
    }

        for (auto& vec : commands) {
            if (vec.empty()) continue;

            string function, key, val, response;
            function = vec[0];

            // Don't access vec[1] unless it exists
            if (vec.size() >= 2)
                key = vec[1];

            if (function == "SET") {
                if (vec.size() == 3) {
                    val = vec[2];

                    {
                        lock_guard<mutex> myLock(mtx);
                        put(key, val);
                    }

                    response = "OK";
                }
                else {
                    response = "Error: SET requires a value";
                }

                send(clientSocket, response.c_str(), response.length(), 0);
            }

            else if (function == "GET") {
                if (vec.size() != 2) {
                    response = "Error: GET requires a key";
                }
                else {
                    lock_guard<mutex> myLock(mtx);
                    response = get(key);
                }

                send(clientSocket, response.c_str(), response.length(), 0);
            }

            else if (function == "DELETE") {
                if (vec.size() != 2) {
                    response = "Error: DELETE requires a key";
                }
                else {
                    lock_guard<mutex> myLock(mtx);
                    response = DELETE(key);
                }

                send(clientSocket, response.c_str(), response.length(), 0);
            }

            else if (function == "EXIT") {
                response = "Goodbye";
                send(clientSocket, response.c_str(), response.length(), 0);

                close(clientSocket);
                return;
            }

            else {
                response = "Unknown command";
                send(clientSocket, response.c_str(), response.length(), 0);
            }
        }
    }

    close(clientSocket);
}




int main(){
    LRUCache(100);

    // ifstream is used to read from file
    ifstream snapshotFile("data.txt");

    if (snapshotFile.is_open()) {
        loadFromFile(snapshotFile); // constructs the cache from at the last snapshot
        snapshotFile.close();
    }

    ifstream logFile("log.aof");

    if (logFile.is_open()) {
        replayLog(logFile); // replays operations past snapshot on the cache
        logFile.close();
    }

    int server_fd = socket(AF_INET, SOCK_STREAM, 0);
    if (server_fd < 0) {
        cout << "Socket creation failed\n";
        return 1;
    }
    // AF_INET -> use IPv4 (32 bytes,four decimal numbers rom 0-255 seperated by .)
    // SOCK_STREAM -> guarenteed order of information and lets us know if it failed

    sockaddr_in serverAddress;
    serverAddress.sin_family=AF_INET; // server uses IP4
    serverAddress.sin_port=htons(5000); //Host TO Network Short, It converts your port number into the format expected on the network.
    serverAddress.sin_addr.s_addr = INADDR_ANY; //means accept connections on any network interface. wifi, ethernet. like aims only works on iith vpn 

    if(bind(server_fd,(sockaddr*)&serverAddress,sizeof(serverAddress))<0){
        cout<<"error failed"<<endl;
        return 1;
    };

    if (listen(server_fd, 5) < 0) {
        cout << "Listen failed\n";
        return 1;
    }
   

    sockaddr_in clientAddress; 
    
    while(true){
        // When a client connect client's actual IP address and port are filled in. That's why you pass a pointer.
        // so you one by one assign sockets to clients and then through threading process them all at a time
        socklen_t clientaddlen=sizeof(clientAddress);
        int clientSocket=accept(server_fd, (sockaddr*)&clientAddress,&clientaddlen);
        if (clientSocket < 0) {
            cout << "Accept failed\n";
            break ;
        }
        thread t(handleClient,clientSocket); // clientSocket value copied by thread and passed to handleClient
        t.detach(); // handleClient now runs independantly
    }
    
    

    close(server_fd);
    return 0;
}
